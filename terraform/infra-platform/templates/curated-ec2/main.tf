data "aws_subnet" "selected" {
  id = var.subnet_id

  lifecycle {
    postcondition {
      condition     = self.vpc_id == var.vpc_id
      error_message = "The selected subnet must belong to the configured VPC."
    }
  }
}

locals {
  core_name_prefix = "ec2--${var.overlay_name}"
  core_tags = {
    Overlay = var.overlay_name
  }
  security_group_configs = merge({
    for alias, group in var.security_groups : alias => {
      name = "${local.core_name_prefix}--sg--${alias}"
      rules = {
        ingress = group.ingress_rules
        egress  = group.egress_rules
      }
    }
    }, anytrue([for instance in values(var.instances) : length(instance.sg_refs) == 0]) ? {
    "@isolated" = {
      name  = "${local.core_name_prefix}--isolated"
      rules = { ingress = {}, egress = {} }
    }
  } : {})

  effective_sg_ids = {
    for name, instance in var.instances : name => {
      for alias in length(instance.sg_refs) == 0 ? ["@isolated"] : instance.sg_refs :
      alias => module.security_group[alias].id
    }
  }

  data_device_names = [for letter in split("", "fghijklmnop") : "/dev/sd${letter}"]
  disks = merge({}, [
    for instance, settings in var.instances : {
      for volume, disk in settings.volumes : "${instance}:${volume}" => {
        instance    = instance
        volume      = volume
        size_gib    = disk.size_gib
        type        = disk.type
        device_name = local.data_device_names[disk.slot]
        mount_path  = disk.mount_path == null ? "/mnt/${volume}" : disk.mount_path
      }
    }
  ]...)
}

module "security_group" {
  source   = "../../modules/security-group"
  for_each = local.security_group_configs

  name   = each.value.name
  vpc_id = data.aws_subnet.selected.vpc_id
  rules  = each.value.rules
  tags   = local.core_tags
}

module "ec2" {
  source   = "../../modules/ec2"
  for_each = var.instances

  name                  = each.key
  subnet_id             = data.aws_subnet.selected.id
  security_group_ids    = values(local.effective_sg_ids[each.key])
  ami_id                = local.selection[each.key].ami_id
  instance_type         = local.selection[each.key].instance_type
  instance_profile_name = aws_iam_instance_profile.guest.name
  tags                  = merge(local.core_tags, { Ec2Overlay = "curated-ec2--${var.overlay_name}" })
}

module "ebs" {
  source   = "../../modules/ebs"
  for_each = local.disks

  name        = "${each.value.instance}--${each.value.volume}"
  instance_id = module.ec2[each.value.instance].instance_id
  # The subnet AZ stays known when the instance is replaced, so its disks do not also get replaced.
  availability_zone = data.aws_subnet.selected.availability_zone
  size_gib          = each.value.size_gib
  type              = each.value.type
  device_name       = each.value.device_name
  tags              = local.core_tags
}
