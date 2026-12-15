# Stage 2: what dbt needs to model the raw feed in Athena. The raw files as a table, a bucket for the Iceberg
# tables dbt builds, and a workgroup that caps what one query can scan.

# A bucket of its own, so the raw bucket stays write-once and Stage 3's dbt role never needs to write to it.
resource "aws_s3_bucket" "lake" {
  bucket = replace(var.bucket_name, "aftershock-raw-", "aftershock-lake-")

  # Everything here can be rebuilt from the raw bucket.
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket = aws_s3_bucket.lake.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "lake" {
  bucket = aws_s3_bucket.lake.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "lake" {
  bucket = aws_s3_bucket.lake.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Query results are only read back once, right after the query. The tables (under tables/) never expire.
resource "aws_s3_bucket_lifecycle_configuration" "lake" {
  bucket = aws_s3_bucket.lake.id

  rule {
    id     = "expire-query-results"
    status = "Enabled"

    filter {
      prefix = "athena-results/"
    }

    expiration {
      days = 7
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

data "aws_iam_policy_document" "lake_bucket" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.lake.arn,
      "${aws_s3_bucket.lake.arn}/*",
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

resource "aws_s3_bucket_policy" "lake" {
  bucket = aws_s3_bucket.lake.id
  policy = data.aws_iam_policy_document.lake_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.lake]
}

resource "aws_glue_catalog_database" "aftershock" {
  name        = "aftershock"
  description = "USGS earthquake feed: the raw snapshots, and the Iceberg tables dbt builds from them"
}

# One row per landed file. The feed spreads a single JSON document over many lines, which Athena's line-based JSON
# SerDes can't read; the Ion SerDe can, since JSON is a subset of Ion.
resource "aws_glue_catalog_table" "raw_feed" {
  name          = "raw_feed"
  database_name = aws_glue_catalog_database.aftershock.name
  description   = "Every landed version of the USGS all_day feed, one row per file, unchanged"
  table_type    = "EXTERNAL_TABLE"

  # Partition projection: Athena works the partitions out from these ranges, so there is no crawler and no
  # partition to register as new hours land. dt is a UTC date, and NOW is evaluated in UTC too.
  parameters = {
    "EXTERNAL"                  = "TRUE"
    "projection.enabled"        = "true"
    "projection.dt.type"        = "date"
    "projection.dt.format"      = "yyyy-MM-dd"
    "projection.dt.range"       = "2026-12-14,NOW"
    "projection.hour.type"      = "integer"
    "projection.hour.range"     = "0,23"
    "projection.hour.digits"    = "2"
    "storage.location.template" = "s3://${aws_s3_bucket.raw.bucket}/raw/usgs/all_day/dt=$${dt}/hour=$${hour}/"
  }

  partition_keys {
    name = "dt"
    type = "string"
  }

  partition_keys {
    name = "hour"
    type = "string"
  }

  storage_descriptor {
    location      = "s3://${aws_s3_bucket.raw.bucket}/raw/usgs/all_day/"
    input_format  = "com.amazon.ionhiveserde.formats.IonInputFormat"
    output_format = "com.amazon.ionhiveserde.formats.IonOutputFormat"

    ser_de_info {
      serialization_library = "com.amazon.ionhiveserde.IonHiveSerDe"
    }

    columns {
      name = "metadata"
      type = "struct<generated:bigint,count:int>"
    }

    # Only the fields the models use. The files keep the rest, so adding one is a change here, not a reload.
    # decimal, not double: the SerDe reads 2.5 as an exact decimal and fails on a cast to double, while decimal
    # takes both the 2.5 and the 2 that the feed mixes in one field.
    columns {
      name = "features"
      type = "array<struct<id:string,properties:struct<mag:decimal(38,18),magtype:string,place:string,time:bigint,updated:bigint,status:string,type:string,net:string,ids:string>,geometry:struct<coordinates:array<decimal(38,18)>>>>"
    }
  }
}

resource "aws_athena_workgroup" "aftershock" {
  name          = "aftershock"
  description   = "Aftershock's dbt runs and ad hoc queries"
  force_destroy = true

  configuration {
    # Callers can't opt out of the result location or the scan limit.
    enforce_workgroup_configuration = true

    # A query that would scan more than 1 GB is cancelled: half a cent at $5 per TB. A daily run reads two or
    # three dates of raw files (32 to 47 MB).
    bytes_scanned_cutoff_per_query = 1073741824

    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake.bucket}/athena-results/"

      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}
