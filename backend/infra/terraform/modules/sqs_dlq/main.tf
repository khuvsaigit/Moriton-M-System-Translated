variable "name" { type = string }
variable "kms_key_arn" { type = string }
variable "visibility_timeout_seconds" {
  type    = number
  default = 60
}
variable "max_receive_count" {
  type    = number
  default = 5
}
variable "fifo" {
  type    = bool
  default = false
}
variable "tags" { type = map(string) }

resource "aws_sqs_queue" "dlq" {
  name                        = var.fifo ? "${var.name}-dlq.fifo" : "${var.name}-dlq"
  fifo_queue                  = var.fifo
  sqs_managed_sse_enabled     = var.kms_key_arn == "" ? true : false
  kms_master_key_id           = var.kms_key_arn == "" ? null : var.kms_key_arn
  content_based_deduplication = var.fifo
  tags                        = var.tags
}
resource "aws_sqs_queue" "main" {
  name                        = var.fifo ? "${var.name}.fifo" : var.name
  fifo_queue                  = var.fifo
  visibility_timeout_seconds  = var.visibility_timeout_seconds
  sqs_managed_sse_enabled     = var.kms_key_arn == "" ? true : false
  kms_master_key_id           = var.kms_key_arn == "" ? null : var.kms_key_arn
  content_based_deduplication = var.fifo
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.dlq.arn
    maxReceiveCount     = var.max_receive_count
  })
  tags = var.tags
}

output "queue_url" { value = aws_sqs_queue.main.url }
output "queue_arn" { value = aws_sqs_queue.main.arn }
output "dlq_arn" { value = aws_sqs_queue.dlq.arn }
