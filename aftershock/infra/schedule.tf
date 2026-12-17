# Every 15 minutes, on the minute it was created, with no flexible window.
#
# A schedule can't carry tags, but a schedule group can, so the schedule gets a group of its own: it carries
# project = aftershock, and the role's trust policy is scoped to it.

resource "aws_scheduler_schedule_group" "aftershock" {
  name = "aftershock"
}

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    # Confused-deputy guard: only schedules in this account's aftershock group may use the role.
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }

    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_scheduler_schedule_group.aftershock.arn]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "aftershock-scheduler-role"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
}

data "aws_iam_policy_document" "scheduler" {
  statement {
    sid       = "InvokeIngestOnly"
    actions   = ["lambda:InvokeFunction"]
    resources = [aws_lambda_function.ingest.arn]
  }
}

resource "aws_iam_role_policy" "scheduler" {
  name   = "invoke-aftershock-ingest"
  role   = aws_iam_role.scheduler.id
  policy = data.aws_iam_policy_document.scheduler.json
}

resource "aws_scheduler_schedule" "ingest" {
  name       = "aftershock-ingest"
  group_name = aws_scheduler_schedule_group.aftershock.name

  schedule_expression = "rate(15 minutes)"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.ingest.arn
    role_arn = aws_iam_role.scheduler.arn

    # Logged by the function, so a scheduled run can be told from a manual one and matched to its slot.
    # Not jsonencode: it writes < and > as \u003c and \u003e, and Scheduler then leaves the placeholder as it is.
    input = "{\"trigger\":\"schedule\",\"scheduled_time\":\"<aws.scheduler.scheduled-time>\"}"

    # Retries of the hand-off to Lambda (throttling, a service error). Errors inside the function are retried by
    # Lambda; see aws_lambda_function_event_invoke_config in ingest.tf.
    retry_policy {
      maximum_retry_attempts       = 2
      maximum_event_age_in_seconds = 600
    }
  }

  depends_on = [aws_iam_role_policy.scheduler]
}
