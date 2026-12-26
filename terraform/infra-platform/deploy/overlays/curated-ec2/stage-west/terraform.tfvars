aws_profile    = "curated-ec2-stage-west"
aws_account_id = "444455556666"
aws_region     = "us-west-2"
vpc_id         = "vpc-0123456789abcdef0"
subnet_id      = "subnet-0123456789abcdef0"

security_groups = {
  app = {
    egress_rules = {
      https = { ip_protocol = "tcp", from_port = 443, to_port = 443, cidr_ipv4 = "0.0.0.0/0" }
    }
  }
}

instances = {
  api = {
    arch       = "arm64"
    size       = "small"
    sg_refs    = ["app"]
    custom_ami = { ami_id = "ami-0123456789abcdef0" }
  }
}
