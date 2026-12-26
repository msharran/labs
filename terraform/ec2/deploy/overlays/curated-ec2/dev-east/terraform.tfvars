aws_profile    = "curated-ec2-dev-east"
aws_account_id = "111122223333"
aws_region     = "us-east-1"
vpc_id         = "vpc-0123456789abcdef0"
subnet_id      = "subnet-0123456789abcdef0"

security_groups = {
  app = {
    ingress_rules = {
      internal-https = { ip_protocol = "tcp", from_port = 443, to_port = 443, cidr_ipv4 = "10.0.0.0/8" }
    }
    egress_rules = {
      https = { ip_protocol = "tcp", from_port = 443, to_port = 443, cidr_ipv4 = "0.0.0.0/0" }
    }
  }
  internal = {
    ingress_rules = {
      app = { ip_protocol = "tcp", from_port = 8443, to_port = 8443, cidr_ipv4 = "10.0.0.0/8" }
    }
  }
}

instances = {
  api = {
    arch    = "x86_64"
    size    = "small"
    sg_refs = ["app", "internal"]
    volumes = {
      cache = { size_gib = 8, type = "gp3", slot = 0 }
      data  = { size_gib = 16, type = "gp2", slot = 1, mount_path = "/mnt/app-data" }
    }
  }
  worker = { arch = "x86_64", size = "small", sg_refs = ["app"] }
}
