variable "name" { type = string }
variable "cidr_block" { type = string }
variable "availability_zones" {
  type = list(string)
  validation {
    condition     = length(var.availability_zones) >= 2 && length(distinct(var.availability_zones)) == length(var.availability_zones)
    error_message = "Use at least two distinct Availability Zones."
  }
}
variable "app_subnet_cidrs" {
  type = list(string)
  validation {
    condition     = length(var.app_subnet_cidrs) == length(var.availability_zones)
    error_message = "Provide one application subnet CIDR per Availability Zone."
  }
}
variable "db_subnet_cidrs" {
  type = list(string)
  validation {
    condition     = length(var.db_subnet_cidrs) == length(var.availability_zones)
    error_message = "Provide one database subnet CIDR per Availability Zone."
  }
}
variable "public_subnet_cidrs" {
  type    = list(string)
  default = []
  validation {
    condition     = length(var.public_subnet_cidrs) == 0 || length(var.public_subnet_cidrs) == length(var.availability_zones)
    error_message = "If public subnets are needed for an approved ALB, provide one per Availability Zone."
  }
}
variable "enable_nat_gateway" {
  type    = bool
  default = false
  validation {
    condition     = !var.enable_nat_gateway || length(var.public_subnet_cidrs) >= 2
    error_message = "NAT requires approved public subnets in at least two Availability Zones."
  }
}
variable "enable_postgres_ingress" {
  type    = bool
  default = false
}
variable "tags" { type = map(string) }

resource "aws_vpc" "this" {
  cidr_block           = var.cidr_block
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = merge(var.tags, { Name = "${var.name}-vpc" })
}
resource "aws_subnet" "app" {
  count                   = length(var.availability_zones)
  vpc_id                  = aws_vpc.this.id
  availability_zone       = var.availability_zones[count.index]
  cidr_block              = var.app_subnet_cidrs[count.index]
  map_public_ip_on_launch = false
  tags                    = merge(var.tags, { Name = "${var.name}-app-${count.index + 1}", NetworkTier = "private-app" })
}
resource "aws_subnet" "db" {
  count                   = length(var.availability_zones)
  vpc_id                  = aws_vpc.this.id
  availability_zone       = var.availability_zones[count.index]
  cidr_block              = var.db_subnet_cidrs[count.index]
  map_public_ip_on_launch = false
  tags                    = merge(var.tags, { Name = "${var.name}-db-${count.index + 1}", NetworkTier = "isolated-db" })
}
resource "aws_subnet" "public" {
  count                   = length(var.public_subnet_cidrs)
  vpc_id                  = aws_vpc.this.id
  availability_zone       = var.availability_zones[count.index]
  cidr_block              = var.public_subnet_cidrs[count.index]
  map_public_ip_on_launch = true
  tags                    = merge(var.tags, { Name = "${var.name}-public-${count.index + 1}", NetworkTier = "public-edge" })
}

resource "aws_route_table" "app" {
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = "${var.name}-app-private" })
}
resource "aws_route_table_association" "app" {
  count          = length(aws_subnet.app)
  subnet_id      = aws_subnet.app[count.index].id
  route_table_id = aws_route_table.app.id
}
resource "aws_route_table" "db" {
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = "${var.name}-db-isolated", NetworkTier = "isolated-db" })
}
resource "aws_route_table_association" "db" {
  count          = length(aws_subnet.db)
  subnet_id      = aws_subnet.db[count.index].id
  route_table_id = aws_route_table.db.id
}
resource "aws_internet_gateway" "this" {
  count  = length(var.public_subnet_cidrs) > 0 ? 1 : 0
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = "${var.name}-igw" })
}
resource "aws_route_table" "public" {
  count  = length(var.public_subnet_cidrs) > 0 ? 1 : 0
  vpc_id = aws_vpc.this.id
  tags   = merge(var.tags, { Name = "${var.name}-public" })
}
resource "aws_route" "public_internet" {
  count                  = length(var.public_subnet_cidrs) > 0 ? 1 : 0
  route_table_id         = aws_route_table.public[0].id
  destination_cidr_block = "0.0.0.0/0"
  gateway_id             = aws_internet_gateway.this[0].id
}
resource "aws_route_table_association" "public" {
  count          = length(aws_subnet.public)
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public[0].id
}
resource "aws_eip" "nat" {
  count  = var.enable_nat_gateway ? 1 : 0
  domain = "vpc"
  tags   = merge(var.tags, { Name = "${var.name}-nat-eip" })
  depends_on = [aws_internet_gateway.this]
}
resource "aws_nat_gateway" "this" {
  count         = var.enable_nat_gateway ? 1 : 0
  allocation_id = aws_eip.nat[0].id
  subnet_id     = aws_subnet.public[0].id
  tags          = merge(var.tags, { Name = "${var.name}-nat" })
  depends_on    = [aws_internet_gateway.this]
  lifecycle {
    precondition {
      condition     = length(aws_subnet.public) > 0
      error_message = "A NAT Gateway requires approved public subnets and an Internet Gateway."
    }
  }
}
resource "aws_route" "app_nat" {
  count                  = var.enable_nat_gateway ? 1 : 0
  route_table_id         = aws_route_table.app.id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.this[0].id
}

resource "aws_security_group" "clinical" {
  name        = "${var.name}-clinical"
  description = "Clinical ECS tasks; no unsolicited ingress by default"
  vpc_id      = aws_vpc.this.id
  egress {
    protocol    = "-1"
    from_port   = 0
    to_port     = 0
    cidr_blocks = ["0.0.0.0/0"]
  }
  tags = merge(var.tags, { Name = "${var.name}-clinical" })
}
resource "aws_security_group" "rds" {
  name        = "${var.name}-postgres"
  description = "PostgreSQL accepts traffic only from Clinical tasks"
  vpc_id      = aws_vpc.this.id
  tags = merge(var.tags, { Name = "${var.name}-postgres" })
}
resource "aws_vpc_security_group_ingress_rule" "postgres_from_clinical" {
  count                        = var.enable_postgres_ingress ? 1 : 0
  security_group_id            = aws_security_group.rds.id
  referenced_security_group_id = aws_security_group.clinical.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  description                  = "PostgreSQL from Clinical ECS security group only"
  tags                         = var.tags
}
resource "aws_security_group" "endpoints" {
  name        = "${var.name}-endpoints"
  description = "HTTPS from Clinical tasks to AWS service endpoints"
  vpc_id      = aws_vpc.this.id
  ingress {
    description     = "HTTPS from Clinical ECS"
    protocol        = "tcp"
    from_port       = 443
    to_port         = 443
    security_groups = [aws_security_group.clinical.id]
  }
  tags = merge(var.tags, { Name = "${var.name}-endpoints" })
}

data "aws_region" "current" {}
resource "aws_vpc_endpoint" "interface" {
  for_each            = toset(["ecr.api", "ecr.dkr", "logs", "secretsmanager"])
  vpc_id              = aws_vpc.this.id
  service_name        = "com.amazonaws.${data.aws_region.current.name}.${each.value}"
  vpc_endpoint_type   = "Interface"
  private_dns_enabled = true
  subnet_ids          = aws_subnet.app[*].id
  security_group_ids  = [aws_security_group.endpoints.id]
  tags                = merge(var.tags, { Name = "${var.name}-${replace(each.value, ".", "-")}-endpoint" })
}
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  service_name      = "com.amazonaws.${data.aws_region.current.name}.s3"
  vpc_endpoint_type = "Gateway"
  route_table_ids   = [aws_route_table.app.id]
  tags              = merge(var.tags, { Name = "${var.name}-s3-endpoint" })
}

output "vpc_id" { value = aws_vpc.this.id }
output "app_subnet_ids" { value = aws_subnet.app[*].id }
output "db_subnet_ids" { value = aws_subnet.db[*].id }
output "public_subnet_ids" { value = aws_subnet.public[*].id }
output "clinical_security_group_id" { value = aws_security_group.clinical.id }
output "rds_security_group_id" { value = aws_security_group.rds.id }
