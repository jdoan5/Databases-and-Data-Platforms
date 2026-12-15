# Stage 3: let GitHub Actions run dbt without a stored AWS key. GitHub signs a token saying which repository and
# branch a job runs for; AWS trades it for credentials that last an hour, if the role below accepts those claims.

locals {
  github_repo = "jdoan5/Databases-and-Data-Platforms"

  glue_arn = "arn:aws:glue:us-east-1:${data.aws_caller_identity.current.account_id}"
}

# One per AWS account. If another project needs it too, it should look this up rather than create a second.
resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "dbt_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    # An exact match, no wildcard: only jobs on this repository's main branch. A pull request's token says
    # pull_request instead, so a fork can't use the role.
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${local.github_repo}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "dbt" {
  name                 = "aftershock-dbt-role"
  description          = "Runs the daily dbt build from GitHub Actions"
  assume_role_policy   = data.aws_iam_policy_document.dbt_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "dbt" {
  statement {
    sid = "Query"
    actions = [
      "athena:GetQueryExecution",
      "athena:GetQueryResults",
      "athena:GetWorkGroup",
      "athena:StartQueryExecution",
      "athena:StopQueryExecution",
    ]
    resources = [aws_athena_workgroup.aftershock.arn]
  }

  statement {
    sid = "Tables"
    actions = [
      "glue:CreateTable",
      "glue:DeleteTable",
      "glue:DeleteTableVersion",
      "glue:GetDatabase",
      "glue:GetDatabases",
      "glue:GetPartitions",
      "glue:GetTable",
      "glue:GetTableVersions",
      "glue:GetTables",
      "glue:UpdateTable",
    ]
    resources = [
      "${local.glue_arn}:catalog",
      "${local.glue_arn}:database/${aws_glue_catalog_database.aftershock.name}",
      "${local.glue_arn}:table/${aws_glue_catalog_database.aftershock.name}/*",
    ]
  }

  # raw_feed sits in the same database, but Terraform owns it.
  statement {
    sid       = "KeepRawTable"
    effect    = "Deny"
    actions   = ["glue:DeleteTable", "glue:UpdateTable"]
    resources = ["${local.glue_arn}:table/${aws_glue_catalog_table.raw_feed.database_name}/${aws_glue_catalog_table.raw_feed.name}"]
  }

  statement {
    sid       = "ListBuckets"
    actions   = ["s3:GetBucketLocation", "s3:ListBucket"]
    resources = [aws_s3_bucket.raw.arn, aws_s3_bucket.lake.arn]
  }

  statement {
    sid       = "ReadRaw"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.raw.arn}/raw/usgs/*"]
  }

  statement {
    sid = "WriteLake"
    actions = [
      "s3:AbortMultipartUpload",
      "s3:DeleteObject",
      "s3:GetObject",
      "s3:PutObject",
    ]
    resources = [
      "${aws_s3_bucket.lake.arn}/athena-results/*",
      "${aws_s3_bucket.lake.arn}/tables/*",
    ]
  }
}

resource "aws_iam_role_policy" "dbt" {
  name   = "build-tables"
  role   = aws_iam_role.dbt.id
  policy = data.aws_iam_policy_document.dbt.json
}
