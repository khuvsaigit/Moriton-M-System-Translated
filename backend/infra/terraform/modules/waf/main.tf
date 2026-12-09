variable "name" { type = string }
variable "alb_arn" { type = string }
variable "approved_rate_limit" {
  type        = number
  description = "Client-approved per-IP request threshold per five-minute window."
  validation {
    condition     = var.approved_rate_limit >= 100 && var.approved_rate_limit <= 2000000
    error_message = "Set a client-approved AWS WAF rate limit between 100 and 2,000,000 requests per five-minute window."
  }
}
variable "tags" { type = map(string) }

resource "aws_wafv2_web_acl" "this" {
  name        = var.name
  description = "Regional web protections for the Moriton Clinical ALB"
  scope       = "REGIONAL"

  default_action { allow {} }

  rule {
    name     = "AWSManagedCommonRuleSet"
    priority = 10
    override_action { none {} }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesCommonRuleSet"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name}-common-rules"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "AWSManagedKnownBadInputs"
    priority = 20
    override_action { none {} }
    statement {
      managed_rule_group_statement {
        name        = "AWSManagedRulesKnownBadInputsRuleSet"
        vendor_name = "AWS"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name}-known-bad-inputs"
      sampled_requests_enabled   = true
    }
  }

  rule {
    name     = "ApprovedPerIpRateLimit"
    priority = 30
    action { block {} }
    statement {
      rate_based_statement {
        limit              = var.approved_rate_limit
        aggregate_key_type = "IP"
      }
    }
    visibility_config {
      cloudwatch_metrics_enabled = true
      metric_name                = "${var.name}-rate-limit"
      sampled_requests_enabled   = true
    }
  }

  visibility_config {
    cloudwatch_metrics_enabled = true
    metric_name                = var.name
    sampled_requests_enabled   = true
  }
  tags = var.tags
}

resource "aws_wafv2_web_acl_association" "alb" {
  resource_arn = var.alb_arn
  web_acl_arn  = aws_wafv2_web_acl.this.arn
}

output "web_acl_arn" { value = aws_wafv2_web_acl.this.arn }
