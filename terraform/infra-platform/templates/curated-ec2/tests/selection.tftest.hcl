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
  mock_data "aws_ssm_parameter" {
    defaults = { insecure_value = "ami-0123456789abcdef0" }
  }
  mock_data "aws_ami" {
    defaults = {
      id                  = "ami-0123456789abcdef0"
      architecture        = "x86_64"
      image_owner_alias   = "amazon"
      ena_support         = true
      root_device_type    = "ebs"
      state               = "available"
      virtualization_type = "hvm"
      boot_mode           = ""
    }
  }
  mock_data "aws_ec2_instance_type_offerings" {
    defaults = { instance_types = ["m6i.large", "m7i.large", "m6g.large", "m7g.large"] }
  }
}

mock_provider "external" {
  override_during = plan

  mock_data "external" {
    defaults = {
      result = {
        catalog = jsonencode({
          boot_modes = {
            "m7i.large" = ["uefi", "legacy-bios"]
            "m6i.large" = ["uefi", "legacy-bios"]
            "m7g.large" = ["uefi"]
            "m6g.large" = ["uefi"]
          }
          type_issues   = { api = {} }
          custom_images = {}
        })
      }
    }
  }
}

variables {
  aws_profile    = "unit-test"
  aws_region     = "us-east-1"
  aws_account_id = "111122223333"
  overlay_name   = "selection-test"
  subnet_id      = "subnet-0123456789abcdef0"
  vpc_id         = "vpc-0123456789abcdef0"
  instances      = { api = { arch = "amd64", size = "small" } }
}

run "default_and_preferred_type" {
  command = plan

  assert {
    condition = (
      local.selection.api.ami_id == "ami-0123456789abcdef0" &&
      local.selection.api.instance_type == "m7i.large" &&
      data.aws_ssm_parameter.selection_default["x86_64"].name == "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
    )
    error_message = "Normalize amd64, use the x86_64 default and preserve catalog order over offering order."
  }
}

run "missing_custom_and_preferred_metadata" {
  command = plan

  variables {
    security_groups = { web = {} }
    instances = {
      worker = { arch = "amd64", size = "small" }
      api = {
        arch    = "arm64", size = "small", custom_ami = { ami_id = "ami-12345678" }, sg_refs = ["web"]
        volumes = { logs = { size_gib = 5, type = "gp3", slot = 2 } }
      }
    }
  }

  override_data {
    target = data.external.selection_catalog[0]
    values = {
      result = {
        catalog = jsonencode({
          boot_modes = { "m7i.large" = ["legacy-bios"], "m6i.large" = ["legacy-bios"], "m6g.large" = ["uefi"] }
          type_issues = {
            api    = { "m7g.large" = "instance type metadata not returned" }
            worker = {}
          }
          custom_images = {}
        })
      }
    }
  }

  override_data {
    target = data.aws_ec2_instance_type_offerings.selection["worker"]
    values = { instance_types = ["m6i.large"] }
  }

  override_data {
    target = data.aws_ami.selection_default["arm64"]
    values = {
      id                  = "ami-0123456789abcdef0"
      architecture        = "arm64"
      image_owner_alias   = "amazon"
      ena_support         = true
      root_device_type    = "ebs"
      state               = "available"
      virtualization_type = "hvm"
      boot_mode           = ""
    }
  }

  assert {
    condition = (
      local.selection.api.ami_id == "ami-0123456789abcdef0" &&
      local.selection.api.instance_type == "m6g.large" &&
      data.aws_ssm_parameter.selection_default["arm64"].name == "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
    )
    error_message = "A custom lookup miss and missing first-candidate metadata must select the ARM default and second candidate."
  }

  assert {
    condition = (
      join(",", keys(output.instances)) == "api,worker" &&
      output.instances.worker.instance_type == "m6i.large" &&
      join(",", keys(output.instances.api.security_group_ids)) == "web" &&
      join(",", keys(output.instances.worker.security_group_ids)) == "@isolated" &&
      join(",", keys(module.ebs)) == "api:logs" &&
      output.data_volumes.api.logs.device_name == "/dev/sdh" &&
      output.data_volumes.api.logs.mount_path == "/mnt/logs" &&
      local.security_group_configs.web.name == "ec2--selection-test--sg--web"
    )
    error_message = "Keep selection, module addresses, security group names, and disk slots tied to their map keys."
  }
}

run "custom_with_skipped_preferred_type" {
  command = plan

  variables {
    instances = {
      api = { arch = "x86_64", size = "small", custom_ami = { ami_id = "ami-12345678" }, skip_instance_types = ["m7i.large"] }
    }
  }

  override_data {
    target = data.external.selection_catalog[0]
    values = {
      result = {
        catalog = jsonencode({
          boot_modes    = { "m7i.large" = ["uefi"], "m6i.large" = ["uefi"] }
          type_issues   = { api = {} }
          custom_images = { api = { ami_id = "ami-12345678", boot_mode = "uefi" } }
        })
      }
    }
  }

  assert {
    condition = (
      length(data.aws_ssm_parameter.selection_default) == 0 &&
      local.selection.api.ami_id == "ami-12345678" && local.selection.api.instance_type == "m6i.large"
    )
    error_message = "Use the available custom image without a default lookup, and apply the skip list."
  }
}

run "invalid_default" {
  command = plan

  override_data {
    target = data.aws_ami.selection_default["x86_64"]
    values = {
      id                  = "ami-0123456789abcdef0"
      architecture        = "x86_64"
      image_owner_alias   = "aws-marketplace"
      ena_support         = true
      root_device_type    = "ebs"
      state               = "available"
      virtualization_type = "hvm"
      boot_mode           = ""
    }
  }

  expect_failures = [data.aws_ami.selection_default["x86_64"]]
}

run "no_offers" {
  command = plan

  override_data {
    target = data.aws_ec2_instance_type_offerings.selection["api"]
    values = { instance_types = [] }
  }

  expect_failures = [data.aws_ec2_instance_type_offerings.selection["api"]]
}

run "no_usable_metadata" {
  command = plan

  override_data {
    target = data.external.selection_catalog[0]
    values = {
      result = {
        catalog = jsonencode({
          boot_modes = {}
          type_issues = {
            api = {
              "m7i.large" = "instance type metadata not returned"
              "m6i.large" = "metadata lacks on-demand support"
            }
          }
          custom_images = {}
        })
      }
    }
  }

  expect_failures = [data.aws_ec2_instance_type_offerings.selection["api"]]
}

run "pin_bypasses_discovery" {
  command = plan

  variables {
    instances = {
      api = { arch = "arm64", size = "large", selection_pin = { ami_id = "ami-12345678", instance_type = "m6g.xlarge" } }
    }
  }

  assert {
    condition = (
      length(data.external.selection_catalog) == 0 &&
      length(data.aws_ec2_instance_type_offerings.selection) == 0 &&
      length(data.aws_ssm_parameter.selection_default) == 0 &&
      local.selection.api.ami_id == "ami-12345678" && local.selection.api.instance_type == "m6g.xlarge"
    )
    error_message = "A pinned instance must use its pair without discovery."
  }
}
