variable "aws_account_id" {
  type        = string
  description = "Moriton-approved Non-Production AWS account ID."
  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "Enter the approved 12-digit Non-Production account ID."
  }
}
variable "aws_region" {
  type        = string
  default     = "ap-southeast-2"
  description = "Temporary UAT Region is Sydney; switch to Seoul only after the account and client-approved deployment boundary are ready."
  validation {
    condition     = contains(["ap-southeast-2", "ap-northeast-2"], var.aws_region)
    error_message = "Use the temporary UAT Region ap-southeast-2 or the separately approved target ap-northeast-2."
  }
}
variable "resource_owner" { type = string }
variable "cost_center" { type = string }
variable "kms_admin_role_arns" { type = list(string) }
variable "kms_user_role_arns" { type = list(string) }
variable "vpc_cidr" { type = string }
variable "availability_zones" {
  type = list(string)
  validation {
    condition     = length(var.availability_zones) >= 2 && length(distinct(var.availability_zones)) == length(var.availability_zones)
    error_message = "Provide at least two distinct Availability Zones in the selected, client-approved Region."
  }
}
variable "app_subnet_cidrs" { type = list(string) }
variable "db_subnet_cidrs" { type = list(string) }
variable "public_subnet_cidrs" {
  type    = list(string)
  default = []
}
variable "enable_nat_gateway" {
  type    = bool
  default = false
}
variable "ecr_repository_name" {
  type    = string
  default = "moriton-nonprod-clinical"
}
variable "github_repository_url" { type = string }
variable "github_build_branch" { type = string }
variable "github_connection_arn" { type = string }
variable "rds_settings" {
  type = object({
    engine_version           = string
    instance_class           = string
    allocated_storage_gib    = number
    master_username          = string
    backup_retention_days    = number
    deletion_protection      = bool
    final_snapshot_identifier = string
  })
  default     = null
  description = "Leave null for the network/build foundation phase. Set only after Moriton approves the PostgreSQL engine, class, storage, backups, and deletion behavior."
  validation {
    condition = var.rds_settings == null || (
      var.rds_settings.allocated_storage_gib >= 20 &&
      var.rds_settings.backup_retention_days >= 1 &&
      var.rds_settings.backup_retention_days <= 35 &&
      length(var.rds_settings.engine_version) > 0 &&
      length(var.rds_settings.instance_class) > 0 &&
      length(var.rds_settings.master_username) > 0 &&
      length(var.rds_settings.final_snapshot_identifier) > 0
    )
    error_message = "RDS settings must be approved, storage must be at least 20 GiB, backup retention must be 1–35 days, and identifiers must be supplied."
  }
}
variable "log_retention_days" {
  type = number
  validation {
    condition     = contains([1, 3, 5, 7, 14, 30, 60, 90, 120, 150, 180, 365, 400, 545, 731, 1096, 1827, 2192, 2557, 2922, 3288, 3653], var.log_retention_days)
    error_message = "Choose a supported CloudWatch Logs retention period in days."
  }
}
variable "clinical_service" {
  type = object({
    image_uri                 = string
    cpu                       = string
    memory                    = string
    database_url_secret_arn   = string
    migration_database_url_secret_arn = string
    django_secret_arn         = string
    allowed_hosts             = string
    cognito_issuer             = string
    cognito_app_client_id      = string
    schedule = optional(object({
      start_schedule_expression       = string
      daily_stop_schedule_expression  = string
      schedule_timezone               = string
      manual_override_role_arns       = list(string)
      alert_email_addresses           = list(string)
    }))
  })
  default     = null
  description = "Leave null for foundation-only provisioning. Supply after image build and secret creation to add the Clinical ECS service."
  validation {
    condition = var.clinical_service == null || (
      var.rds_settings != null &&
      length(var.clinical_service.image_uri) > 0 &&
      length(var.clinical_service.database_url_secret_arn) > 0 &&
      length(var.clinical_service.migration_database_url_secret_arn) > 0 &&
      length(var.clinical_service.django_secret_arn) > 0 &&
      startswith(var.clinical_service.cognito_issuer, "https://cognito-idp.") &&
      length(var.clinical_service.cognito_app_client_id) > 0 &&
      length(var.clinical_service.cpu) > 0 &&
      length(var.clinical_service.memory) > 0 &&
      (var.clinical_service.schedule == null || (
        length(var.clinical_service.schedule.start_schedule_expression) > 0 &&
        length(var.clinical_service.schedule.daily_stop_schedule_expression) > 0 &&
        length(var.clinical_service.schedule.schedule_timezone) > 0 &&
        length(var.clinical_service.schedule.manual_override_role_arns) > 0 &&
        length(var.clinical_service.schedule.alert_email_addresses) > 0
      ))
    )
    error_message = "Clinical ECS requires approved RDS, task size, built image, runtime secret ARNs, and Cognito issuer/app-client configuration."
  }
}
