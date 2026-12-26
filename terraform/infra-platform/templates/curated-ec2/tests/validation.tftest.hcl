mock_provider "aws" {
  override_during = plan

  mock_data "aws_subnet" {
    defaults = {
      availability_zone    = "us-east-1a"
      availability_zone_id = "use1-az1"
      vpc_id               = "vpc-0123456789abcdef0"
    }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws" }
  }
}

mock_provider "external" {}

variables {
  aws_profile    = "unit-test"
  aws_region     = "us-east-1"
  aws_account_id = "111122223333"
  overlay_name   = "validation-test"
  subnet_id      = "subnet-0123456789abcdef0"
  vpc_id         = "vpc-0123456789abcdef0"
  instances = {
    api = { arch = "amd64", size = "small", selection_pin = { ami_id = "ami-12345678", instance_type = "m7i.large" } }
  }
}

run "unknown_security_group" {
  command = plan

  variables {
    instances = {
      api = {
        arch    = "amd64", size = "small", selection_pin = { ami_id = "ami-12345678", instance_type = "m7i.large" }
        sg_refs = ["undeclared"]
      }
    }
  }

  expect_failures = [var.instances]
}

run "duplicate_disk_slot" {
  command = plan

  variables {
    instances = {
      api = {
        arch = "amd64", size = "small", selection_pin = { ami_id = "ami-12345678", instance_type = "m7i.large" }
        volumes = {
          data = { size_gib = 5, type = "gp3", slot = 2 }
          logs = { size_gib = 5, type = "gp3", slot = 2 }
        }
      }
    }
  }

  expect_failures = [var.instances]
}

run "overlapping_mount_paths" {
  command = plan

  variables {
    instances = {
      api = {
        arch = "amd64", size = "small", selection_pin = { ami_id = "ami-12345678", instance_type = "m7i.large" }
        volumes = {
          data = { size_gib = 5, type = "gp3", slot = 0 }
          logs = { size_gib = 5, type = "gp3", slot = 1, mount_path = "/mnt/data/logs" }
        }
      }
    }
  }

  expect_failures = [var.instances]
}

run "subnet_in_wrong_vpc" {
  command = plan

  variables {
    vpc_id = "vpc-11111111111111111"
  }

  expect_failures = [data.aws_subnet.selected]
}
