locals {
  common_tags = {
    Environment = "NonProduction"
    Project     = "Moriton"
    Service     = "Clinical"
    Owner       = var.resource_owner
    CostCenter  = var.cost_center
    ManagedBy   = "Terraform"
  }
}

module "kms" {
  source              = "../../modules/kms"
  name                = "moriton-nonprod-clinical"
  description         = "Non-Production Clinical data encryption key"
  key_admin_role_arns = var.kms_admin_role_arns
  key_user_role_arns  = concat(var.kms_user_role_arns, ["arn:aws:iam::${var.aws_account_id}:role/moriton-nonprod-clinical-ecs-execution"])
  via_services        = ["rds.${var.aws_region}.amazonaws.com", "secretsmanager.${var.aws_region}.amazonaws.com"]
  deletion_window_days = 30
  tags                = local.common_tags
}

module "network" {
  source              = "../../modules/vpc"
  name                = "moriton-nonprod-clinical"
  cidr_block          = var.vpc_cidr
  availability_zones  = var.availability_zones
  app_subnet_cidrs    = var.app_subnet_cidrs
  db_subnet_cidrs     = var.db_subnet_cidrs
  public_subnet_cidrs = var.public_subnet_cidrs
  enable_nat_gateway  = var.enable_nat_gateway
  enable_postgres_ingress = var.rds_settings != null
  tags                = local.common_tags
}

module "logs_and_backups" {
  source             = "../../modules/observability"
  name_prefix        = "moriton-nonprod-clinical"
  log_retention_days = var.log_retention_days
  tags               = local.common_tags
}

module "ecr" {
  source = "../../modules/ecr"
  name   = var.ecr_repository_name
  tags   = local.common_tags
}

module "codebuild" {
  source            = "../../modules/codebuild"
  project_name      = "moriton-nonprod-clinical-image"
  repository_url    = var.github_repository_url
  branch            = var.github_build_branch
  connection_arn    = var.github_connection_arn
  buildspec_path    = "backend/buildspec-clinical.yml"
  ecr_repository_arn = module.ecr.repository_arn
  ecr_repository_name = var.ecr_repository_name
  log_retention_days = var.log_retention_days
  tags              = local.common_tags
}

module "rds" {
  count = var.rds_settings == null ? 0 : 1
  source                 = "../../modules/rds"
  identifier             = "moriton-nonprod-clinical"
  engine_version         = try(var.rds_settings.engine_version, "")
  instance_class         = try(var.rds_settings.instance_class, "")
  allocated_storage_gib  = try(var.rds_settings.allocated_storage_gib, 20)
  database_name          = "clinical_db"
  master_username        = try(var.rds_settings.master_username, "")
  subnet_ids             = module.network.db_subnet_ids
  security_group_ids     = [module.network.rds_security_group_id]
  kms_key_arn            = module.kms.key_arn
  backup_retention_days  = try(var.rds_settings.backup_retention_days, 1)
  deletion_protection    = try(var.rds_settings.deletion_protection, false)
  final_snapshot_identifier = try(var.rds_settings.final_snapshot_identifier, "not-approved-final-snapshot")
  tags                   = local.common_tags
}

module "iam" {
  source             = "../../modules/iam"
  name_prefix        = "moriton-nonprod-clinical"
  ecr_repository_arn = module.ecr.repository_arn
  log_group_arn      = module.logs_and_backups.clinical_log_group_arn
  kms_key_arn        = module.kms.key_arn
  secret_arns = var.clinical_service == null ? [] : [
    var.clinical_service.database_url_secret_arn,
    var.clinical_service.django_secret_arn,
    var.clinical_service.migration_database_url_secret_arn,
  ]
  tags = local.common_tags
}

module "clinical_service" {
  count  = var.clinical_service == null || var.rds_settings == null ? 0 : 1
  source = "../../modules/ecs_fargate"
  name   = "moriton-nonprod-clinical"
  image_uri = try(var.clinical_service.image_uri, "not-built-yet")
  cpu       = try(var.clinical_service.cpu, "")
  memory    = try(var.clinical_service.memory, "")
  desired_count = 0
  subnet_ids = module.network.app_subnet_ids
  security_group_ids = [module.network.clinical_security_group_id]
  execution_role_arn = module.iam.execution_role_arn
  task_role_arn      = module.iam.task_role_arn
  log_group_name    = module.logs_and_backups.clinical_log_group_name
  secret_arns = {
    DATABASE_URL     = try(var.clinical_service.database_url_secret_arn, "")
    DJANGO_SECRET_KEY = try(var.clinical_service.django_secret_arn, "")
  }
  migration_secret_arns = {
    DATABASE_URL     = try(var.clinical_service.migration_database_url_secret_arn, "")
    DJANGO_SECRET_KEY = try(var.clinical_service.django_secret_arn, "")
  }
  environment = {
    MORITON_ENVIRONMENT = "nonproduction"
    DJANGO_DEBUG        = "0"
    DJANGO_ALLOWED_HOSTS = try(var.clinical_service.allowed_hosts, "clinical")
    MORITON_COGNITO_ISSUER = try(var.clinical_service.cognito_issuer, "")
    MORITON_COGNITO_APP_CLIENT_ID = try(var.clinical_service.cognito_app_client_id, "")
  }
  tags = local.common_tags
}

module "clinical_schedule" {
  count  = var.clinical_service == null || var.rds_settings == null || try(var.clinical_service.schedule, null) == null ? 0 : 1
  source = "../../modules/rds_ecs_schedule"
  name_prefix = "moriton-nonprod-clinical"
  db_identifier = module.rds[0].db_instance_id
  cluster_arn = module.clinical_service[0].cluster_arn
  service_name = "moriton-nonprod-clinical"
  service_arn = module.clinical_service[0].service_arn
  start_schedule_expression = try(var.clinical_service.schedule.start_schedule_expression, "")
  daily_stop_schedule_expression = try(var.clinical_service.schedule.daily_stop_schedule_expression, "")
  schedule_timezone = try(var.clinical_service.schedule.schedule_timezone, "")
  manual_override_role_arns = try(var.clinical_service.schedule.manual_override_role_arns, [])
  alert_email_addresses = try(var.clinical_service.schedule.alert_email_addresses, [])
  tags = local.common_tags
}

output "rds_endpoint" {
  value = var.rds_settings == null ? null : module.rds[0].endpoint
}
output "rds_master_secret_arn" {
  value     = var.rds_settings == null ? null : module.rds[0].master_user_secret_arn
  sensitive = true
}
output "ecr_repository_url" {
  value = module.ecr.repository_url
}
output "clinical_service_arn" {
  value = var.clinical_service == null || var.rds_settings == null ? null : module.clinical_service[0].service_arn
}
output "clinical_cluster_arn" {
  value = var.clinical_service == null || var.rds_settings == null ? null : module.clinical_service[0].cluster_arn
}
output "clinical_app_subnet_ids" {
  value = module.network.app_subnet_ids
}
output "clinical_security_group_id" {
  value = module.network.clinical_security_group_id
}
output "clinical_migration_task_definition_arn" {
  value = var.clinical_service == null || var.rds_settings == null ? null : module.clinical_service[0].migration_task_definition_arn
}
output "clinical_schedule_alert_topic_arn" {
  value = try(module.clinical_schedule[0].alert_topic_arn, null)
}
