variable "name" { type = string }
variable "origin_domain_name" { type = string }
variable "domain_name" { type = string }
variable "hosted_zone_id" { type = string }
variable "viewer_certificate_arn" { type = string }
variable "price_class" {
  type        = string
  description = "Client-approved CloudFront price class. Seoul coverage requires a class that includes Asia Pacific edge locations."
  validation {
    condition     = contains(["PriceClass_200", "PriceClass_All"], var.price_class)
    error_message = "Choose PriceClass_200 or PriceClass_All so Asia Pacific viewers are included."
  }
}
variable "tags" { type = map(string) }

resource "aws_cloudfront_distribution" "this" {
  enabled         = true
  comment         = var.name
  aliases         = [var.domain_name]
  price_class     = var.price_class
  is_ipv6_enabled = true
  origin {
    domain_name = var.origin_domain_name
    origin_id   = "${var.name}-origin"
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }
  default_cache_behavior {
    allowed_methods        = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods         = ["GET", "HEAD"]
    target_origin_id       = "${var.name}-origin"
    viewer_protocol_policy = "redirect-to-https"
    compress               = true
    forwarded_values {
      query_string = true
      headers      = ["Authorization", "Origin", "Content-Type"]
      cookies { forward = "all" }
    }
    min_ttl     = 0
    default_ttl = 0
    max_ttl     = 0
  }
  restrictions {
    geo_restriction { restriction_type = "none" }
  }
  viewer_certificate {
    acm_certificate_arn      = var.viewer_certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
  lifecycle {
    precondition {
      condition     = length(split(":", var.viewer_certificate_arn)) > 3 && split(":", var.viewer_certificate_arn)[3] == "us-east-1"
      error_message = "CloudFront viewer certificates must be ACM certificates in us-east-1."
    }
  }
  tags = var.tags
}
resource "aws_route53_record" "this" {
  zone_id = var.hosted_zone_id
  name    = var.domain_name
  type    = "A"
  alias {
    name                   = aws_cloudfront_distribution.this.domain_name
    zone_id                = aws_cloudfront_distribution.this.hosted_zone_id
    evaluate_target_health = false
  }
}

output "distribution_id" { value = aws_cloudfront_distribution.this.id }
output "distribution_domain_name" { value = aws_cloudfront_distribution.this.domain_name }
