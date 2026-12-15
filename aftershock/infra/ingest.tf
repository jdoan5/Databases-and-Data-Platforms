# The ingest function: one Python file, no dependencies, so the package is a zip of handler.py.

locals {
  function_name = "aftershock-ingest"
  raw_prefix    = "raw/usgs/"
}

data "archive_file" "ingest" {
  type        = "zip"
  source_file = "${path.module}/../ingest/handler.py"
  output_path = "${path.module}/.build/ingest.zip"
}

# Created here rather than by Lambda on first run, so it has a retention and Terraform removes it on destroy.
resource "aws_cloudwatch_log_group" "ingest" {
  name              = "/aws/lambda/${local.function_name}"
  retention_in_days = 7
}

# --- the function's role: add (never replace) objects under raw/usgs/ in this bucket, write its own logs ----------

data "aws_iam_policy_document" "ingest_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "ingest" {
  name               = "${local.function_name}-role"
  assume_role_policy = data.aws_iam_policy_document.ingest_assume.json
}

data "aws_iam_policy_document" "ingest" {
  statement {
    sid       = "PutRawFeedWriteOnce"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.raw.arn}/${local.raw_prefix}*"]

    # Only a conditional PUT (If-None-Match: *), which S3 refuses with a 412 when the key exists: the function can
    # add raw objects but can't overwrite one, even with a bug in the code. The form AWS documents for enforcing
    # conditional writes; it also rules out multipart uploads and copies, which the function doesn't use.
    condition {
      test     = "Null"
      variable = "s3:if-none-match"
      values   = ["false"]
    }
  }

  statement {
    sid     = "WriteOwnLogs"
    actions = ["logs:CreateLogStream", "logs:PutLogEvents"]
    # <log group arn>:* covers the group's own streams (the form AWS's Lambda logging docs use), and no other group
    resources = ["${aws_cloudwatch_log_group.ingest.arn}:*"]
  }
}

resource "aws_iam_role_policy" "ingest" {
  name   = "put-raw-and-log"
  role   = aws_iam_role.ingest.id
  policy = data.aws_iam_policy_document.ingest.json
}

# --- the function ---------------------------------------------------------------------------------------------------

resource "aws_lambda_function" "ingest" {
  function_name    = local.function_name
  description      = "Lands the USGS all_day GeoJSON feed in S3, unchanged"
  role             = aws_iam_role.ingest.arn
  runtime          = "python3.15"
  architectures    = ["arm64"]
  handler          = "handler.lambda_handler"
  filename         = data.archive_file.ingest.output_path
  source_code_hash = data.archive_file.ingest.output_base64sha256
  timeout          = 30

  # Memory also sets the CPU share. Runs 15 minutes apart are nearly always cold starts, and importing boto3 on
  # one took 6.8 s at 128 MB against 1.9 s at 512 MB, for about the same GB-seconds (README, Results).
  memory_size = 512

  environment {
    variables = {
      BUCKET_NAME = aws_s3_bucket.raw.bucket
    }
  }

  logging_config {
    log_format = "Text"
    log_group  = aws_cloudwatch_log_group.ingest.name
  }

  depends_on = [aws_iam_role_policy.ingest]
}

# EventBridge Scheduler invokes Lambda asynchronously, so a run that raises is retried by Lambda, not by the
# schedule's retry policy (that one covers failing to hand the event to Lambda at all). Two retries, about one and
# three minutes later, within the same feed hour; an event older than 10 minutes is dropped, the next run is due.
resource "aws_lambda_function_event_invoke_config" "ingest" {
  function_name                = aws_lambda_function.ingest.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 600
}
