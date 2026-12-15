output "bucket" {
  description = "The raw bucket"
  value       = aws_s3_bucket.raw.bucket
}

output "function_name" {
  description = "The ingest Lambda"
  value       = aws_lambda_function.ingest.function_name
}

output "schedule_name" {
  description = "The EventBridge Scheduler schedule, as group/name"
  value       = "${aws_scheduler_schedule.ingest.group_name}/${aws_scheduler_schedule.ingest.name}"
}

output "log_group" {
  description = "The function's CloudWatch log group (7-day retention)"
  value       = aws_cloudwatch_log_group.ingest.name
}

output "ingest_role_arn" {
  description = "The function's role, for aws iam simulate-principal-policy"
  value       = aws_iam_role.ingest.arn
}

output "lake_bucket" {
  description = "The bucket for the Iceberg tables and Athena query results"
  value       = aws_s3_bucket.lake.bucket
}

output "workgroup" {
  description = "The Athena workgroup dbt runs in"
  value       = aws_athena_workgroup.aftershock.name
}

output "dbt_role_arn" {
  description = "The role GitHub Actions assumes to run dbt"
  value       = aws_iam_role.dbt.arn
}
