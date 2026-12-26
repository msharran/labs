terraform {
  required_providers {
    aws = { source = "hashicorp/aws" }
  }
}

variable "name" {
  type = string
}

variable "vpc_id" {
  type = string
}

variable "rules" {
  type = object({
    ingress = map(object({
      ip_protocol                  = string
      from_port                    = optional(number)
      to_port                      = optional(number)
      cidr_ipv4                    = optional(string)
      cidr_ipv6                    = optional(string)
      referenced_security_group_id = optional(string)
      description                  = optional(string)
    }))
    egress = map(object({
      ip_protocol                  = string
      from_port                    = optional(number)
      to_port                      = optional(number)
      cidr_ipv4                    = optional(string)
      cidr_ipv6                    = optional(string)
      referenced_security_group_id = optional(string)
      description                  = optional(string)
    }))
  })

  validation {
    condition = alltrue(flatten([
      for direction in [var.rules.ingress, var.rules.egress] : [
        for rule in values(direction) :
        length([for peer in [rule.cidr_ipv4, rule.cidr_ipv6, rule.referenced_security_group_id] : peer if peer != null]) == 1 &&
        (rule.cidr_ipv4 == null || can(cidrnetmask(rule.cidr_ipv4))) &&
        (rule.cidr_ipv6 == null || can(regex(":", cidrsubnet(rule.cidr_ipv6, 0, 0)))) &&
        (rule.referenced_security_group_id == null || can(regex("^sg-([0-9a-f]{8}|[0-9a-f]{17})$", rule.referenced_security_group_id))) &&
        (rule.ip_protocol == "-1" ? rule.from_port == null && rule.to_port == null :
          try(contains(["tcp", "udp"], rule.ip_protocol) &&
            rule.from_port == floor(rule.from_port) && rule.to_port == floor(rule.to_port) &&
        rule.from_port >= 0 && rule.from_port <= rule.to_port && rule.to_port <= 65535, false))
      ]
    ]))
    error_message = "Each rule must have exactly one valid CIDR or security group peer, and valid ports for tcp/udp (none for -1)."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}

locals {
  rules = {
    for direction, rules in { ingress = var.rules.ingress, egress = var.rules.egress } : direction => {
      for key, rule in rules : key => merge(rule, {
        cidr_ipv4 = try(cidrsubnet(rule.cidr_ipv4, 0, 0), null)
        cidr_ipv6 = try(cidrsubnet(rule.cidr_ipv6, 0, 0), null)
      })
    }
  }
}

resource "aws_security_group" "this" {
  name        = var.name
  description = "Managed security group for ${var.name}"
  vpc_id      = var.vpc_id
  tags        = merge(var.tags, { Name = var.name })

  lifecycle {
    precondition {
      condition = alltrue([
        for rules in values(local.rules) : length(rules) == length(distinct([
          for rule in values(rules) : jsonencode([
            rule.ip_protocol, rule.from_port, rule.to_port, rule.cidr_ipv4, rule.cidr_ipv6, rule.referenced_security_group_id
          ])
        ]))
      ])
      error_message = "Security group rules must not duplicate an effective permission in the same direction."
    }
  }
}

resource "aws_vpc_security_group_ingress_rule" "this" {
  for_each = local.rules.ingress

  security_group_id            = aws_security_group.this.id
  ip_protocol                  = each.value.ip_protocol
  from_port                    = each.value.from_port
  to_port                      = each.value.to_port
  cidr_ipv4                    = each.value.cidr_ipv4
  cidr_ipv6                    = each.value.cidr_ipv6
  referenced_security_group_id = each.value.referenced_security_group_id
  description                  = each.value.description
  tags                         = var.tags
}

resource "aws_vpc_security_group_egress_rule" "this" {
  for_each = local.rules.egress

  security_group_id            = aws_security_group.this.id
  ip_protocol                  = each.value.ip_protocol
  from_port                    = each.value.from_port
  to_port                      = each.value.to_port
  cidr_ipv4                    = each.value.cidr_ipv4
  cidr_ipv6                    = each.value.cidr_ipv6
  referenced_security_group_id = each.value.referenced_security_group_id
  description                  = each.value.description
  tags                         = var.tags
}

output "id" {
  value = aws_security_group.this.id
}
