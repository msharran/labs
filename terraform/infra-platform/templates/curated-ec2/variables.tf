variable "aws_profile" {
  type     = string
  nullable = false

  validation {
    condition     = trimspace(var.aws_profile) != ""
    error_message = "Set a nonempty AWS profile."
  }
}

variable "aws_region" {
  type     = string
  nullable = false

  validation {
    condition     = can(regex("^[a-z]{2}(-[a-z0-9]+)+-[0-9]+$", var.aws_region))
    error_message = "Set a valid AWS region name."
  }
}

variable "aws_account_id" {
  type     = string
  nullable = false

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "Set a 12-digit AWS account ID."
  }
}

variable "vpc_id" {
  type     = string
  nullable = false

  validation {
    condition     = can(regex("^vpc-([0-9a-f]{8}|[0-9a-f]{17})$", var.vpc_id))
    error_message = "Set a valid VPC ID."
  }
}

variable "subnet_id" {
  type     = string
  nullable = false

  validation {
    condition     = can(regex("^subnet-([0-9a-f]{8}|[0-9a-f]{17})$", var.subnet_id))
    error_message = "Set a valid subnet ID."
  }
}

variable "overlay_name" {
  type     = string
  nullable = false

  validation {
    condition     = length(var.overlay_name) <= 24 && can(regex("^[a-z][a-z0-9]*(-[a-z0-9]+)*$", var.overlay_name))
    error_message = "The overlay name must be 1–24 lowercase letters, digits, or single hyphens, and start with a letter."
  }
}

variable "security_groups" {
  type = map(object({
    ingress_rules = optional(map(object({
      ip_protocol                  = string
      from_port                    = optional(number)
      to_port                      = optional(number)
      cidr_ipv4                    = optional(string)
      cidr_ipv6                    = optional(string)
      referenced_security_group_id = optional(string)
      description                  = optional(string)
    })), {})
    egress_rules = optional(map(object({
      ip_protocol                  = string
      from_port                    = optional(number)
      to_port                      = optional(number)
      cidr_ipv4                    = optional(string)
      cidr_ipv6                    = optional(string)
      referenced_security_group_id = optional(string)
      description                  = optional(string)
    })), {})
  }))
  default  = {}
  nullable = false

  validation {
    condition = alltrue([
      for key in concat(keys(var.security_groups), flatten([
        for group in values(var.security_groups) : concat(keys(group.ingress_rules), keys(group.egress_rules))
      ])) : length(key) <= 24 && can(regex("^[a-z][a-z0-9]*(-[a-z0-9]+)*$", key))
    ])
    error_message = "Security group and rule keys must be 1–24 lowercase letters, digits, or single hyphens, and start with a letter."
  }
}

variable "instances" {
  type = map(object({
    arch = string
    size = string
    custom_ami = optional(object({
      ami_id = string
    }))
    skip_instance_types = optional(list(string), [])
    selection_pin = optional(object({
      ami_id        = string
      instance_type = string
    }))
    volumes = optional(map(object({
      size_gib   = number
      type       = string
      slot       = number
      mount_path = optional(string)
    })), {})
    sg_refs = optional(list(string), [])
  }))
  nullable = false

  validation {
    condition = length(var.instances) > 0 && alltrue([
      for key in concat(keys(var.instances), flatten([
        for instance in values(var.instances) : keys(instance.volumes)
      ])) : length(key) <= 24 && can(regex("^[a-z][a-z0-9]*(-[a-z0-9]+)*$", key))
    ])
    error_message = "Set at least one instance. Instance and disk keys must be 1–24 lowercase letters, digits, or single hyphens, and start with a letter."
  }

  validation {
    condition = alltrue([
      for instance in values(var.instances) :
      try(contains(["arm64", "x86_64", "amd64"], instance.arch) && contains(["small", "large", "xlarge"], instance.size), false)
    ])
    error_message = "Each instance must use arch arm64, x86_64, or amd64 and size small, large, or xlarge."
  }

  validation {
    condition = alltrue([
      for instance in values(var.instances) :
      (instance.custom_ami == null || can(regex("^ami-([0-9a-f]{8}|[0-9a-f]{17})$", instance.custom_ami.ami_id))) &&
      (instance.selection_pin == null || (
        can(regex("^ami-([0-9a-f]{8}|[0-9a-f]{17})$", instance.selection_pin.ami_id)) &&
        can(regex("^[a-z0-9]+[.][a-z0-9]+$", instance.selection_pin.instance_type)) &&
        length(instance.skip_instance_types) == 0
      )) &&
      alltrue([for type in instance.skip_instance_types : can(regex("^[a-z0-9]+[.][a-z0-9]+$", type))])
    ])
    error_message = "Use valid AMI IDs and instance type names. Do not combine selection_pin with skip_instance_types."
  }

  validation {
    condition = alltrue([
      for instance in values(var.instances) :
      length(instance.sg_refs) == length(distinct(instance.sg_refs)) &&
      alltrue([for alias in instance.sg_refs : contains(keys(var.security_groups), alias)])
    ])
    error_message = "Each instance must reference only declared security group aliases, without duplicates."
  }

  validation {
    condition = alltrue([
      for instance in values(var.instances) :
      try(sum(concat([0], [for disk in values(instance.volumes) : disk.size_gib])) <= 50 &&
        length(instance.volumes) == length(distinct([for disk in values(instance.volumes) : disk.slot])) &&
        alltrue([
          for disk in values(instance.volumes) : contains(["gp2", "gp3"], disk.type) &&
          disk.size_gib >= 1 && disk.size_gib == floor(disk.size_gib) &&
          disk.slot >= 0 && disk.slot <= 10 && disk.slot == floor(disk.slot)
      ]), false)
    ])
    error_message = "Disks must use gp2 or gp3, positive integer GiB (50 GiB total per instance), and unique integer slots 0–10."
  }

  validation {
    condition = alltrue(flatten([
      for instance in values(var.instances) : [
        for key, disk in instance.volumes :
        can(regex("^/mnt(/[a-zA-Z0-9][a-zA-Z0-9._-]*)+$", disk.mount_path == null ? "/mnt/${key}" : disk.mount_path)) &&
        alltrue([
          for other_key, other_disk in instance.volumes :
          !startswith("${other_disk.mount_path == null ? "/mnt/${other_key}" : other_disk.mount_path}/", "${disk.mount_path == null ? "/mnt/${key}" : disk.mount_path}/")
          if other_key != key
        ])
      ]
    ]))
    error_message = "Disk mounts must be distinct, non-overlapping paths below /mnt with safe path segments."
  }
}
