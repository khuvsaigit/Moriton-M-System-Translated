variable "name" { type = string }
variable "image_uri" { type = string }
variable "cpu" { type = string }
variable "memory" { type = string }
variable "container_port" {
  type    = number
  default = 8000
}
variable "desired_count" {
  type    = number
  default = 0
}
variable "subnet_ids" { type = list(string) }
variable "security_group_ids" { type = list(string) }
variable "execution_role_arn" { type = string }
variable "task_role_arn" { type = string }
variable "log_group_name" { type = string }
variable "secret_arns" {
  type    = map(string)
  default = {}
}
variable "migration_secret_arns" {
  type    = map(string)
  default = {}
}
variable "environment" {
  type    = map(string)
  default = {}
}
variable "tags" { type = map(string) }

resource "aws_ecs_cluster" "this" {
  name = var.name
  tags = var.tags
}
resource "aws_ecs_task_definition" "this" {
  family                   = var.name
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memory
  execution_role_arn       = var.execution_role_arn
  task_role_arn            = var.task_role_arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  container_definitions = jsonencode([{
    name      = var.name
    image     = var.image_uri
    essential = true
    portMappings = [{ containerPort = var.container_port, protocol = "tcp" }]
    environment = [for name, value in var.environment : { name = name, value = value }]
    secrets     = [for name, valueFrom in var.secret_arns : { name = name, valueFrom = valueFrom }]
    healthCheck = {
      command     = ["CMD-SHELL", "python -c \"import urllib.request; urllib.request.urlopen('http://127.0.0.1:${var.container_port}/api/v1/health/ready', timeout=3)\""]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 60
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = var.log_group_name
        "awslogs-region"        = data.aws_region.current.name
        "awslogs-stream-prefix" = "clinical"
      }
    }
  }])
  tags = var.tags
}
resource "aws_ecs_task_definition" "migration" {
  family                   = "${var.name}-migration"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.cpu
  memory                   = var.memory
  execution_role_arn       = var.execution_role_arn
  task_role_arn            = var.task_role_arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  container_definitions = jsonencode([{
    name      = "${var.name}-migration"
    image     = var.image_uri
    essential = true
    command   = ["python", "manage.py", "migrate", "--noinput"]
    environment = [for name, value in var.environment : { name = name, value = value }]
    secrets     = [for name, valueFrom in var.migration_secret_arns : { name = name, valueFrom = valueFrom }]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        "awslogs-group"         = var.log_group_name
        "awslogs-region"        = data.aws_region.current.name
        "awslogs-stream-prefix" = "clinical-migration"
      }
    }
  }])
  tags = var.tags
}
data "aws_region" "current" {}
resource "aws_ecs_service" "this" {
  name                   = var.name
  cluster                = aws_ecs_cluster.this.arn
  task_definition        = aws_ecs_task_definition.this.arn
  launch_type            = "FARGATE"
  desired_count          = var.desired_count
  enable_execute_command = false
  deployment_minimum_healthy_percent = 0
  deployment_maximum_percent         = 200
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  network_configuration {
    subnets          = var.subnet_ids
    security_groups  = var.security_group_ids
    assign_public_ip = false
  }
  lifecycle {
    ignore_changes = [desired_count]
  }
  tags = var.tags
}

output "cluster_arn" { value = aws_ecs_cluster.this.arn }
output "service_arn" { value = aws_ecs_service.this.arn }
output "task_definition_arn" { value = aws_ecs_task_definition.this.arn }
output "migration_task_definition_arn" { value = aws_ecs_task_definition.migration.arn }
