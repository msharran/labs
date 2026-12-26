terraform {
  required_version = ">= 1.10.0, < 2.0.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75.0"
    }
  }
}

provider "aws" {
  profile             = var.aws_profile
  region              = var.aws_region
  allowed_account_ids = [var.aws_account_id]
}

output "deployment_profile" {
  value = var.aws_profile
}

output "deployment_target" {
  value = {
    account_id = var.aws_account_id
    region     = var.aws_region
    vpc_id     = var.vpc_id
    subnet_id  = var.subnet_id
  }
}
