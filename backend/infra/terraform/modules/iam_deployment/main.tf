variable "role_name" { type = string }
variable "trusted_principal_arns" {
  type = list(string)
  validation {
    condition     = length(var.trusted_principal_arns) > 0 && alltrue([for arn in var.trusted_principal_arns : startswith(arn, "arn:")])
    error_message = "Provide the approved CI runner or deployment role ARNs."
  }
}
variable "approved_policy_json" {
  type        = string
  description = "Explicitly approved Non-Production deployment permissions; do not pass AdministratorAccess."
  validation {
    condition     = can(jsondecode(var.approved_policy_json)) && can(regex("\"Version\"", var.approved_policy_json))
    error_message = "Supply a valid, reviewed IAM policy document."
  }
}
variable "max_session_duration_seconds" {
  type    = number
  default = 3600
  validation {
    condition     = var.max_session_duration_seconds >= 900 && var.max_session_duration_seconds <= 3600
    error_message = "Deployment role sessions must be 15–60 minutes."
  }
}
variable "tags" { type = map(string) }

resource "aws_iam_role" "this" {
  name                 = var.role_name
  max_session_duration = var.max_session_duration_seconds
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{ Effect = "Allow", Principal = { AWS = var.trusted_principal_arns }, Action = "sts:AssumeRole" }]
  })
  tags = var.tags
}
resource "aws_iam_role_policy" "approved" {
  name   = "${var.role_name}-approved-scope"
  role   = aws_iam_role.this.id
  policy = var.approved_policy_json
}

output "role_arn" { value = aws_iam_role.this.arn }
