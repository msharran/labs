terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}

variable "name" {
  type = string
}

variable "subnet_id" {
  type = string
}

variable "security_group_ids" {
  type = set(string)
}

variable "ami_id" {
  type = string
}

variable "instance_type" {
  type = string
}

variable "instance_profile_name" {
  type = string
}

variable "tags" {
  type    = map(string)
  default = {}
}

resource "aws_network_interface" "primary" {
  subnet_id       = var.subnet_id
  security_groups = var.security_group_ids
  tags            = merge(var.tags, { Name = "${var.name}--primary" })
}

resource "aws_instance" "this" {
  ami                  = var.ami_id
  instance_type        = var.instance_type
  iam_instance_profile = var.instance_profile_name
  monitoring           = true
  tags                 = merge(var.tags, { Name = var.name })

  primary_network_interface {
    network_interface_id = aws_network_interface.primary.id
  }

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 1
    instance_metadata_tags      = "disabled"
  }

  root_block_device {
    encrypted = true
    tags      = merge(var.tags, { Name = "${var.name}--root" })
  }
}

output "instance_id" {
  value = aws_instance.this.id
}

output "primary_eni_id" {
  value = aws_network_interface.primary.id
}

output "private_ip" {
  value = aws_network_interface.primary.private_ip
}

output "availability_zone" {
  value = aws_instance.this.availability_zone
}
