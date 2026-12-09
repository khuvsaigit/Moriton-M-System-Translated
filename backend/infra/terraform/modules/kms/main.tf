variable "name" { type = string }
variable "description" { type = string }
variable "key_admin_role_arns" {
  type = list(string)
  validation {
    condition     = length(var.key_admin_role_arns) > 0 && alltrue([for arn in var.key_admin_role_arns : startswith(arn, "arn:")])
    error_message = "At least one approved IAM role ARN must be a KMS key administrator."
  }
}
variable "key_user_role_arns" {
  type = list(string)
  validation {
    condition     = length(var.key_user_role_arns) > 0 && alltrue([for arn in var.key_user_role_arns : startswith(arn, "arn:")])
    error_message = "At least one approved IAM role ARN must be allowed to use the key through its approved AWS service."
  }
}
variable "via_services" {
  type = list(string)
  validation {
    condition     = length(var.via_services) > 0
    error_message = "Set the explicit AWS service endpoints that may use the key."
  }
}
variable "tags" { type = map(string) }
variable "deletion_window_days" {
  type    = number
  default = 30
  validation {
    condition     = var.deletion_window_days >= 7 && var.deletion_window_days <= 30
    error_message = "KMS deletion window must be 7–30 days."
  }
}

data "aws_caller_identity" "current" {}
data "aws_iam_policy_document" "this" {
  statement {
    sid       = "EnableAccountIAMPolicies"
    effect    = "Allow"
    actions   = ["kms:*"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = ["arn:aws:iam::${data.aws_caller_identity.current.account_id}:root"]
    }
  }
  statement {
    sid    = "KeyAdministration"
    effect = "Allow"
    actions = [
      "kms:CancelKeyDeletion", "kms:CreateGrant", "kms:Describe*",
      "kms:Disable*", "kms:Enable*", "kms:Get*", "kms:List*", "kms:Put*",
      "kms:RevokeGrant", "kms:TagResource", "kms:UntagResource", "kms:Update*"
    ]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = var.key_admin_role_arns
    }
  }
  statement {
    sid    = "UseKeyThroughApprovedAWSService"
    effect = "Allow"
    actions = [
      "kms:Decrypt", "kms:DescribeKey", "kms:Encrypt", "kms:GenerateDataKey*", "kms:ReEncrypt*"
    ]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = var.key_user_role_arns
    }
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = var.via_services
    }
  }
  statement {
    sid       = "AllowRDSGrantForAWSResource"
    effect    = "Allow"
    actions   = ["kms:CreateGrant", "kms:DescribeKey"]
    resources = ["*"]
    principals {
      type        = "AWS"
      identifiers = var.key_user_role_arns
    }
    condition {
      test     = "Bool"
      variable = "kms:GrantIsForAWSResource"
      values   = ["true"]
    }
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = var.via_services
    }
  }
}

resource "aws_kms_key" "this" {
  description                        = var.description
  enable_key_rotation                = true
  deletion_window_in_days            = var.deletion_window_days
  policy                             = data.aws_iam_policy_document.this.json
  bypass_policy_lockout_safety_check = false
  tags                               = var.tags
}
resource "aws_kms_alias" "this" {
  name          = "alias/${var.name}"
  target_key_id = aws_kms_key.this.key_id
}

output "key_arn" { value = aws_kms_key.this.arn }
output "key_id" { value = aws_kms_key.this.key_id }
