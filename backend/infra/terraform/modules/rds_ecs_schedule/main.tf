variable "name_prefix" { type = string }
variable "db_identifier" { type = string }
variable "cluster_arn" { type = string }
variable "service_name" { type = string }
variable "service_arn" { type = string }
variable "start_schedule_expression" { type = string }
variable "daily_stop_schedule_expression" { type = string }
variable "schedule_timezone" { type = string }
variable "manual_override_role_arns" { type = list(string) }
variable "alert_email_addresses" {
  type    = list(string)
  default = []
}
variable "tags" { type = map(string) }

data "aws_region" "current" {}
data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

resource "aws_ssm_parameter" "uat_override" {
  name        = "/moriton/nonproduction/clinical/extended-until"
  description = "Approved one-time UAT extension expiry in RFC3339 UTC format."
  type        = "String"
  value       = "1970-01-01T00:00:00Z"
  overwrite   = false
  tags        = var.tags
  lifecycle { ignore_changes = [value] }
}
resource "aws_iam_role" "override" {
  name = "${var.name_prefix}-uat-override"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { AWS = var.manual_override_role_arns }, Action = "sts:AssumeRole" }]
  })
  tags = var.tags
}
resource "aws_iam_role_policy" "override" {
  name = "${var.name_prefix}-uat-override-parameter"
  role = aws_iam_role.override.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["ssm:PutParameter"], Resource = aws_ssm_parameter.uat_override.arn }]
  })
}

resource "aws_iam_role" "workflow" {
  name = "${var.name_prefix}-schedule-workflow"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "states.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
  tags = var.tags
}
resource "aws_iam_role_policy" "workflow" {
  name = "${var.name_prefix}-schedule-workflow-policy"
  role = aws_iam_role.workflow.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["rds:StartDBInstance", "rds:StopDBInstance"], Resource = "arn:${data.aws_partition.current.partition}:rds:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:db:${var.db_identifier}" },
      { Effect = "Allow", Action = ["rds:DescribeDBInstances"], Resource = "*" },
      { Effect = "Allow", Action = ["ecs:UpdateService", "ecs:DescribeServices"], Resource = var.service_arn },
      { Effect = "Allow", Action = ["ssm:GetParameter"], Resource = aws_ssm_parameter.uat_override.arn }
    ]
  })
}
resource "aws_sfn_state_machine" "start" {
  name     = "${var.name_prefix}-start"
  role_arn = aws_iam_role.workflow.arn
  definition = templatefile("${path.module}/start.asl.json.tftpl", {
    db_identifier = var.db_identifier
    cluster_arn   = var.cluster_arn
    service_name  = var.service_name
  })
  type = "STANDARD"
  tags = var.tags
}
resource "aws_sfn_state_machine" "stop" {
  name     = "${var.name_prefix}-stop"
  role_arn = aws_iam_role.workflow.arn
  definition = templatefile("${path.module}/stop.asl.json.tftpl", {
    db_identifier          = var.db_identifier
    cluster_arn            = var.cluster_arn
    service_name           = var.service_name
    override_parameter_name = aws_ssm_parameter.uat_override.name
  })
  type = "STANDARD"
  tags = var.tags
}
resource "aws_iam_role" "scheduler" {
  name = "${var.name_prefix}-eventbridge-scheduler"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { Service = "scheduler.amazonaws.com" }, Action = "sts:AssumeRole" }]
  })
  tags = var.tags
}
resource "aws_iam_role_policy" "scheduler" {
  name = "${var.name_prefix}-scheduler-start-execution"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["states:StartExecution"], Resource = [aws_sfn_state_machine.start.arn, aws_sfn_state_machine.stop.arn] }]
  })
}
resource "aws_scheduler_schedule" "start" {
  name                         = "${var.name_prefix}-weekday-start"
  schedule_expression          = var.start_schedule_expression
  schedule_expression_timezone = var.schedule_timezone
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_sfn_state_machine.start.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "weekday-schedule", environment = "nonproduction" })
  }
}
resource "aws_scheduler_schedule" "stop" {
  name                         = "${var.name_prefix}-daily-stop-check"
  schedule_expression          = var.daily_stop_schedule_expression
  schedule_expression_timezone = var.schedule_timezone
  flexible_time_window { mode = "OFF" }
  target {
    arn      = aws_sfn_state_machine.stop.arn
    role_arn = aws_iam_role.scheduler.arn
    input    = jsonencode({ source = "daily-stop-check", environment = "nonproduction" })
  }
}
resource "aws_sns_topic" "alerts" {
  name = "${var.name_prefix}-schedule-alerts"
  tags = var.tags
}
resource "aws_sns_topic_subscription" "email" {
  for_each  = toset(var.alert_email_addresses)
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = each.value
}
resource "aws_cloudwatch_event_rule" "workflow_failed" {
  name = "${var.name_prefix}-workflow-failed"
  event_pattern = jsonencode({
    source        = ["aws.states"]
    "detail-type" = ["Step Functions Execution Status Change"]
    detail = {
      status         = ["FAILED", "TIMED_OUT", "ABORTED"]
      stateMachineArn = [aws_sfn_state_machine.start.arn, aws_sfn_state_machine.stop.arn]
    }
  })
  tags = var.tags
}
resource "aws_cloudwatch_event_target" "workflow_failed" {
  rule      = aws_cloudwatch_event_rule.workflow_failed.name
  target_id = "schedule-failure-alert"
  arn       = aws_sns_topic.alerts.arn
}
resource "aws_sns_topic_policy" "events" {
  arn = aws_sns_topic.alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Sid       = "AllowEventBridgePublish"
      Effect    = "Allow"
      Principal = { Service = "events.amazonaws.com" }
      Action    = "sns:Publish"
      Resource  = aws_sns_topic.alerts.arn
      Condition = { ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.workflow_failed.arn } }
    }]
  })
}

output "override_parameter_name" { value = aws_ssm_parameter.uat_override.name }
output "manual_override_role_arn" { value = aws_iam_role.override.arn }
output "alert_topic_arn" { value = aws_sns_topic.alerts.arn }
