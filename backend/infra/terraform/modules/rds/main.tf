variable "identifier" { type = string }
variable "engine_version" { type = string }
variable "instance_class" { type = string }
variable "allocated_storage_gib" {
  type = number
  validation {
    condition     = var.allocated_storage_gib >= 20
    error_message = "PostgreSQL RDS storage must meet the AWS minimum; 4 GiB is unsupported."
  }
}
variable "database_name" { type = string }
variable "master_username" { type = string }
variable "subnet_ids" { type = list(string) }
variable "security_group_ids" { type = list(string) }
variable "kms_key_arn" { type = string }
variable "backup_retention_days" { type = number }
variable "deletion_protection" { type = bool }
variable "final_snapshot_identifier" { type = string }
variable "tags" { type = map(string) }

resource "aws_db_subnet_group" "this" {
  name       = "${var.identifier}-subnets"
  subnet_ids = var.subnet_ids
  tags       = merge(var.tags, { Name = "${var.identifier}-subnets", NetworkTier = "isolated-db" })
}

resource "aws_db_instance" "this" {
  identifier                   = var.identifier
  engine                       = "postgres"
  engine_version               = var.engine_version
  instance_class               = var.instance_class
  allocated_storage            = var.allocated_storage_gib
  storage_type                 = "gp3"
  storage_encrypted            = true
  kms_key_id                   = var.kms_key_arn
  db_name                      = var.database_name
  username                     = var.master_username
  manage_master_user_password  = true
  db_subnet_group_name         = aws_db_subnet_group.this.name
  vpc_security_group_ids       = var.security_group_ids
  publicly_accessible          = false
  multi_az                     = false
  backup_retention_period      = var.backup_retention_days
  deletion_protection          = var.deletion_protection
  auto_minor_version_upgrade   = true
  copy_tags_to_snapshot        = true
  apply_immediately            = false
  skip_final_snapshot          = false
  final_snapshot_identifier    = var.final_snapshot_identifier
  performance_insights_enabled = false
  tags                         = merge(var.tags, { Name = var.identifier })
}

output "db_instance_id" { value = aws_db_instance.this.id }
output "endpoint" { value = aws_db_instance.this.address }
output "port" { value = aws_db_instance.this.port }
output "master_user_secret_arn" { value = aws_db_instance.this.master_user_secret[0].secret_arn }
