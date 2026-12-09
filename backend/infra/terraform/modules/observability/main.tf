variable "name_prefix" { type = string }
variable "log_retention_days" { type = number }
variable "kms_key_arn" {
  type    = string
  default = null
}
variable "rds_instance_id" {
  type    = string
  default = null
}
variable "ecs_cluster_name" {
  type    = string
  default = null
}
variable "ecs_service_name" {
  type    = string
  default = null
}
variable "backup_vault_name" {
  type    = string
  default = null
}
variable "backup_resource_arns" {
  type    = list(string)
  default = []
}
variable "backup_schedule" {
  type    = string
  default = null
}
variable "tags" { type = map(string) }

resource "aws_cloudwatch_log_group" "clinical" {
  name              = "/moriton/nonproduction/clinical"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.kms_key_arn
  tags              = var.tags
}
resource "aws_cloudwatch_metric_alarm" "rds_cpu" {
  count               = var.rds_instance_id == null ? 0 : 1
  alarm_name          = "${var.name_prefix}-rds-cpu-high"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  metric_name         = "CPUUtilization"
  namespace           = "AWS/RDS"
  period              = 300
  statistic           = "Average"
  threshold           = 80
  dimensions          = { DBInstanceIdentifier = var.rds_instance_id }
  treat_missing_data  = "notBreaching"
  tags                = var.tags
}
resource "aws_cloudwatch_metric_alarm" "ecs_cpu" {
  count               = var.ecs_cluster_name == null || var.ecs_service_name == null ? 0 : 1
  alarm_name          = "${var.name_prefix}-clinical-ecs-cpu-high"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 2
  metric_name         = "CPUUtilization"
  namespace           = "AWS/ECS"
  period              = 300
  statistic           = "Average"
  threshold           = 80
  dimensions          = { ClusterName = var.ecs_cluster_name, ServiceName = var.ecs_service_name }
  treat_missing_data  = "notBreaching"
  tags                = var.tags
}
resource "aws_backup_vault" "this" {
  count       = var.backup_vault_name == null ? 0 : 1
  name        = var.backup_vault_name
  kms_key_arn = var.kms_key_arn
  tags        = var.tags
}
resource "aws_backup_plan" "this" {
  count = var.backup_vault_name == null ? 0 : 1
  name  = "${var.name_prefix}-backup-plan"
  rule {
    rule_name         = "${var.name_prefix}-daily"
    target_vault_name = aws_backup_vault.this[0].name
    schedule          = var.backup_schedule
    lifecycle { delete_after = 35 }
  }
  lifecycle {
    precondition {
      condition     = var.backup_schedule != null
      error_message = "An approved backup schedule is required when enabling an AWS Backup plan."
    }
  }
  tags = var.tags
}
resource "aws_iam_role" "backup" {
  count = var.backup_vault_name == null ? 0 : 1
  name  = "${var.name_prefix}-backup-role"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [{ Effect = "Allow", Principal = { Service = "backup.amazonaws.com" }, Action = "sts:AssumeRole" }] })
  tags = var.tags
}
resource "aws_iam_role_policy_attachment" "backup" {
  count      = var.backup_vault_name == null ? 0 : 1
  role       = aws_iam_role.backup[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSBackupServiceRolePolicyForBackup"
}
resource "aws_backup_selection" "this" {
  count        = var.backup_vault_name == null || length(var.backup_resource_arns) == 0 ? 0 : 1
  name         = "${var.name_prefix}-selection"
  iam_role_arn = aws_iam_role.backup[0].arn
  plan_id      = aws_backup_plan.this[0].id
  resources    = var.backup_resource_arns
}

output "clinical_log_group_name" { value = aws_cloudwatch_log_group.clinical.name }
output "clinical_log_group_arn" { value = aws_cloudwatch_log_group.clinical.arn }
