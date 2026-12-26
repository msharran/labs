locals {
  selection_suffix = { small = "large", large = "xlarge", xlarge = "2xlarge" }
  selection_families = {
    x86_64 = ["m7i", "m6i"]
    arm64  = ["m7g", "m6g"]
  }
  selection_arch = { for key, settings in var.instances : key => settings.arch == "amd64" ? "x86_64" : settings.arch }
  selection_candidates = {
    for key, settings in var.instances : key => [
      for family in local.selection_families[local.selection_arch[key]] : "${family}.${local.selection_suffix[settings.size]}"
    ]
  }
  selection_discovery = { for key, settings in var.instances : key => settings if settings.selection_pin == null }
}

data "external" "selection_catalog" {
  count   = length(local.selection_discovery) == 0 ? 0 : 1
  program = ["python3", "${path.module}/selection_lookup.py"]

  query = {
    profile    = var.aws_profile
    region     = var.aws_region
    account_id = var.aws_account_id
    requests = jsonencode({
      for key, settings in local.selection_discovery : key => {
        arch       = local.selection_arch[key]
        candidates = local.selection_candidates[key]
        custom_ami = settings.custom_ami == null ? null : settings.custom_ami.ami_id
      }
    })
  }
}

locals {
  selection_catalog = jsondecode(length(local.selection_discovery) == 0 ? jsonencode({
    boot_modes = {}, type_issues = {}, custom_images = {}
  }) : data.external.selection_catalog[0].result.catalog)
  selection_defaults = {
    for key, settings in local.selection_discovery : key => local.selection_arch[key]
    if !contains(keys(local.selection_catalog.custom_images), key)
  }
}

data "aws_ssm_parameter" "selection_default" {
  for_each        = toset(values(local.selection_defaults))
  name            = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-${each.key}"
  with_decryption = false

  lifecycle {
    postcondition {
      condition     = can(regex("^ami-([0-9a-f]{8}|[0-9a-f]{17})$", self.insecure_value))
      error_message = "${self.name} did not return a valid AMI ID."
    }
  }
}

data "aws_ami" "selection_default" {
  for_each = toset(values(local.selection_defaults))
  owners   = ["amazon"]

  filter {
    name   = "image-id"
    values = [data.aws_ssm_parameter.selection_default[each.key].insecure_value]
  }

  lifecycle {
    postcondition {
      condition = (
        self.id == data.aws_ssm_parameter.selection_default[each.key].insecure_value &&
        self.image_owner_alias == "amazon" && self.state == "available" &&
        self.architecture == each.key && self.root_device_type == "ebs" &&
        self.virtualization_type == "hvm" && self.ena_support
      )
      error_message = "AMI ${self.id} from ${data.aws_ssm_parameter.selection_default[each.key].name} is not an available, compatible Amazon AMI."
    }
  }
}

locals {
  selection_images = {
    for key, settings in local.selection_discovery : key => contains(keys(local.selection_defaults), key) ? {
      ami_id    = data.aws_ami.selection_default[local.selection_arch[key]].id
      boot_mode = data.aws_ami.selection_default[local.selection_arch[key]].boot_mode
    } : local.selection_catalog.custom_images[key]
  }
  selection_boot_compatible = {
    for key, settings in local.selection_discovery : key => [
      for candidate in local.selection_candidates[key] : candidate
      if !contains(keys(local.selection_catalog.type_issues[key]), candidate) &&
      length(setintersection(try(toset(local.selection_catalog.boot_modes[candidate]), toset([])), (
        local.selection_images[key].boot_mode == "uefi-preferred" ? ["uefi", "legacy-bios"] :
        [coalesce(local.selection_images[key].boot_mode, local.selection_arch[key] == "arm64" ? "uefi" : "legacy-bios")]
      ))) > 0
    ]
  }
}

data "aws_ec2_instance_type_offerings" "selection" {
  for_each      = local.selection_discovery
  location_type = "availability-zone-id"

  filter {
    name   = "location"
    values = [data.aws_subnet.selected.availability_zone_id]
  }
  filter {
    name   = "instance-type"
    values = local.selection_candidates[each.key]
  }

  lifecycle {
    postcondition {
      condition = length(setsubtract(setintersection(
        self.instance_types, local.selection_boot_compatible[each.key]
      ), each.value.skip_instance_types)) > 0
      error_message = "No eligible instance type for ${each.key} in ${var.aws_region}/${data.aws_subnet.selected.availability_zone_id} with AMI ${local.selection_images[each.key].ami_id}: ${join("; ", [
        for candidate in local.selection_candidates[each.key] : "${candidate}: ${join(", ", compact([
          contains(self.instance_types, candidate) ? "" : "not offered",
          try(local.selection_catalog.type_issues[each.key][candidate], contains(local.selection_boot_compatible[each.key], candidate) ? "" : "AMI boot mode incompatible"),
          contains(each.value.skip_instance_types, candidate) ? "skipped" : ""
        ]))}"
      ])}.${contains(keys(local.selection_defaults), each.key) ? " Default parameter: ${data.aws_ssm_parameter.selection_default[local.selection_arch[each.key]].name}." : ""}"
    }
  }
}

locals {
  selection = {
    for key, settings in var.instances : key => settings.selection_pin == null ? {
      ami_id = local.selection_images[key].ami_id
      instance_type = try([
        for candidate in local.selection_candidates[key] : candidate
        if contains(data.aws_ec2_instance_type_offerings.selection[key].instance_types, candidate) &&
        contains(local.selection_boot_compatible[key], candidate) && !contains(settings.skip_instance_types, candidate)
      ][0], null)
      } : {
      ami_id = settings.selection_pin.ami_id
      # Reject pins outside the declared architecture and exact-size tier without rediscovery.
      instance_type = local.selection_candidates[key][index(local.selection_candidates[key], settings.selection_pin.instance_type)]
    }
  }
}
