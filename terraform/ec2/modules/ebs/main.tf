terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}

variable "name" {
  type = string
}

variable "availability_zone" {
  type = string
}

variable "instance_id" {
  type = string
}

variable "size_gib" {
  type = number
}

variable "type" {
  type = string
}

variable "device_name" {
  type = string
}

variable "tags" {
  type    = map(string)
  default = {}
}

resource "aws_ebs_volume" "this" {
  availability_zone = var.availability_zone
  size              = var.size_gib
  type              = var.type
  encrypted         = true
  tags              = merge(var.tags, { Name = var.name })
}

resource "aws_volume_attachment" "this" {
  device_name = var.device_name
  volume_id   = aws_ebs_volume.this.id
  instance_id = var.instance_id
}

output "volume_id" {
  value      = aws_ebs_volume.this.id
  depends_on = [aws_volume_attachment.this]
}
