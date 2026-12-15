# The raw bucket. Objects land under raw/usgs/all_day/dt=YYYY-MM-DD/hour=HH/<generated>.geojson.
#
# No versioning: every feed version gets its own key (the feed's `generated` time), and the function's role may
# only create objects, never replace one (its PutObject requires If-None-Match: *, see ingest.tf), so there is no
# older version to keep. The history this project is about is in the keys, not in S3 object versions.
#
# No lifecycle rule: the raw history is the product, so nothing expires. The all_day feed is about 150 KB a
# fetch (213 events on 2026-12-14), so 96 objects a day is about 16 MB a day and 5.8 GB a year, about $0.12 a
# month at S3 Standard after a year. A transition to an infrequent-access class would save little at this size
# (and quiet days fall under its 128 KB minimum billable object size). There are no multipart uploads to clean up.

resource "aws_s3_bucket" "raw" {
  bucket = var.bucket_name

  # make destroy removes the bucket with everything landed in it. A real raw zone would set this to false.
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "raw" {
  bucket = aws_s3_bucket.raw.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ACLs off: the bucket owner owns every object.
resource "aws_s3_bucket_ownership_controls" "raw" {
  bucket = aws_s3_bucket.raw.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "raw" {
  bucket = aws_s3_bucket.raw.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256" # SSE-S3: no KMS key to pay for or manage
    }
  }
}

data "aws_iam_policy_document" "raw_bucket" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.raw.arn,
      "${aws_s3_bucket.raw.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "raw" {
  bucket = aws_s3_bucket.raw.id
  policy = data.aws_iam_policy_document.raw_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.raw]
}
