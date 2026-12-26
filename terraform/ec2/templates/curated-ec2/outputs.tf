output "instances" {
  value = {
    for name, instance in module.ec2 : name => merge(instance, {
      ami_id             = local.selection[name].ami_id
      instance_type      = local.selection[name].instance_type
      security_group_ids = local.effective_sg_ids[name]
    })
  }
}

output "selection" {
  value = local.selection
}

output "data_volumes" {
  value = {
    for instance, config in var.instances : instance => {
      for volume in keys(config.volumes) : volume => {
        volume_id   = module.ebs["${instance}:${volume}"].volume_id
        device_name = local.disks["${instance}:${volume}"].device_name
        mount_path  = local.disks["${instance}:${volume}"].mount_path
      }
    }
  }
}

output "security_group_ids" {
  value = { for alias, group in module.security_group : alias => group.id }
}

output "instance_profile_name" {
  value = aws_iam_instance_profile.guest.name
}
