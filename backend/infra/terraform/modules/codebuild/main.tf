variable "project_name" { type = string }
variable "repository_url" { type = string }
variable "branch" { type = string }
variable "connection_arn" { type = string }
variable "buildspec_path" {
  type    = string
  default = "backend/buildspec-clinical.yml"
}
variable "ecr_repository_arn" { type = string }
variable "ecr_repository_name" { type = string }
variable "log_retention_days" { type = number }
variable "tags" { type = map(string) }

data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
resource "aws_cloudwatch_log_group" "this" {
  name              = "/aws/codebuild/${var.project_name}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}
data "aws_iam_policy_document" "trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["codebuild.amazonaws.com"]
    }
  }
}
resource "aws_iam_role" "this" {
  name               = "${var.project_name}-role"
  assume_role_policy = data.aws_iam_policy_document.trust.json
  tags               = var.tags
}
resource "aws_iam_role_policy" "this" {
  name = "${var.project_name}-policy"
  role = aws_iam_role.this.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["logs:CreateLogStream", "logs:PutLogEvents"], Resource = "${aws_cloudwatch_log_group.this.arn}:log-stream:*" },
      { Effect = "Allow", Action = ["ecr:GetAuthorizationToken"], Resource = "*" },
      { Effect = "Allow", Action = ["ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:CompleteLayerUpload", "ecr:DescribeImages", "ecr:InitiateLayerUpload", "ecr:PutImage", "ecr:UploadLayerPart"], Resource = var.ecr_repository_arn },
      { Effect = "Allow", Action = ["codeconnections:UseConnection"], Resource = var.connection_arn }
    ]
  })
}
resource "aws_codebuild_project" "this" {
  name         = var.project_name
  service_role = aws_iam_role.this.arn
  build_timeout = 30
  queued_timeout = 30
  source {
    type            = "GITHUB"
    location        = var.repository_url
    buildspec       = var.buildspec_path
    git_clone_depth = 1
    report_build_status = true
    auth {
      type     = "CODECONNECTIONS"
      resource = var.connection_arn
    }
  }
  source_version = var.branch
  artifacts { type = "NO_ARTIFACTS" }
  environment {
    compute_type                = "BUILD_GENERAL1_SMALL"
    image                       = "aws/codebuild/standard:7.0"
    type                        = "LINUX_CONTAINER"
    image_pull_credentials_type = "CODEBUILD"
    privileged_mode             = true
    environment_variable {
      name  = "AWS_DEFAULT_REGION"
      value = data.aws_region.current.name
    }
    environment_variable {
      name  = "ECR_REPOSITORY"
      value = var.ecr_repository_name
    }
  }
  logs_config {
    cloudwatch_logs {
      group_name  = aws_cloudwatch_log_group.this.name
      stream_name = "build"
      status      = "ENABLED"
    }
  }
  tags = var.tags
}
resource "aws_codebuild_webhook" "this" {
  project_name = aws_codebuild_project.this.name
  build_type   = "BUILD"
  filter_group {
    filter {
      type    = "EVENT"
      pattern = "PUSH"
    }
    filter {
      type    = "HEAD_REF"
      pattern = "^refs/heads/${var.branch}$"
    }
  }
}

output "project_arn" { value = aws_codebuild_project.this.arn }
output "role_arn" { value = aws_iam_role.this.arn }
