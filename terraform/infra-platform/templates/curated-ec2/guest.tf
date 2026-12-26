data "aws_partition" "guest" {}

locals {
  guest_tag             = "curated-ec2--${var.overlay_name}"
  guest_name            = "ec2--${var.overlay_name}--${var.aws_region}--guest"
  guest_manifest_prefix = "/ec2/${local.guest_tag}/guest"
  guest_manifest_arn    = "arn:${data.aws_partition.guest.partition}:ssm:${var.aws_region}:${var.aws_account_id}:parameter${local.guest_manifest_prefix}/*"
  guest_parameter_reads = [
    "ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath", "ssm:GetParameterHistory"
  ]
}

resource "aws_iam_role" "guest" {
  name = local.guest_name
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
  tags = { Overlay = var.overlay_name }
}

resource "aws_iam_role_policy_attachment" "guest_ssm" {
  role       = aws_iam_role.guest.name
  policy_arn = "arn:${data.aws_partition.guest.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "guest" {
  name = "guest"
  role = aws_iam_role.guest.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Deny", Action = local.guest_parameter_reads, NotResource = local.guest_manifest_arn },
      { Effect = "Allow", Action = "ssm:GetParameter", Resource = local.guest_manifest_arn },
      {
        Effect    = "Allow"
        Action    = "cloudwatch:PutMetricData"
        Resource  = "*"
        Condition = { StringEquals = { "cloudwatch:namespace" = "CWAgent" } }
      }
    ]
  })
}

resource "aws_iam_instance_profile" "guest" {
  name       = local.guest_name
  role       = aws_iam_role.guest.name
  tags       = { Overlay = var.overlay_name }
  depends_on = [aws_iam_role_policy_attachment.guest_ssm, aws_iam_role_policy.guest]
}

resource "aws_ssm_parameter" "guest_manifest" {
  for_each = var.instances
  name     = "${local.guest_manifest_prefix}/${module.ec2[each.key].instance_id}"
  type     = "String"
  tier     = "Standard"
  value = jsonencode({
    schema_version = 1
    instance_id    = module.ec2[each.key].instance_id
    mounts = [for key, disk in local.disks : {
      volume_id  = module.ebs[key].volume_id
      mount_path = disk.mount_path
    } if disk.instance == each.key]
  })
  tags = { Overlay = var.overlay_name }
}

locals {
  guest_sources = "${path.module}/guest"
  guest_command = templatefile("${local.guest_sources}/run.sh.tftpl", {
    manifest_prefix = local.guest_manifest_prefix
    # Encode Jinja expressions so SSM does not expand them as document parameters.
    playbook_files = join("\n", [
      for name in sort(tolist(fileset(local.guest_sources, "**/*.yaml"))) :
      "base64 -d > '${name}' <<'CURATED_GUEST_B64'\n${filebase64("${local.guest_sources}/${name}")}\nCURATED_GUEST_B64"
    ])
  })
  guest_document = jsonencode({
    schemaVersion = "2.2"
    description   = "Reconcile CuratedEc2 data mounts and guest metrics"
    mainSteps = [{
      action       = "aws:runShellScript"
      name         = "guest"
      precondition = { StringEquals = ["platformType", "Linux"] }
      inputs = {
        timeoutSeconds = "1500"
        runCommand     = [local.guest_command]
      }
    }]
  })
}

resource "aws_ssm_document" "guest" {
  name            = "${local.guest_name}--${substr(sha256(local.guest_document), 0, 12)}"
  document_type   = "Command"
  document_format = "JSON"
  tags            = { Overlay = var.overlay_name }
  content         = local.guest_document

  lifecycle {
    create_before_destroy = true

    precondition {
      condition     = length(local.guest_document) <= 65536
      error_message = "The guest bundle exceeds the 64 KiB SSM document limit."
    }
  }
}

resource "aws_ssm_association" "guest" {
  association_name    = local.guest_name
  name                = aws_ssm_document.guest.name
  document_version    = "1"
  schedule_expression = "rate(30 minutes)"
  max_concurrency     = "10"
  max_errors          = "100%"

  targets {
    key    = "tag:Ec2Overlay"
    values = [local.guest_tag]
  }

  depends_on = [aws_ssm_parameter.guest_manifest]
}

output "guest" {
  description = "SSM diagnostics coordinates; not a readiness signal."
  value = {
    association_id           = aws_ssm_association.guest.association_id
    aws_account_id           = var.aws_account_id
    aws_region               = var.aws_region
    manifest_prefix          = local.guest_manifest_prefix
    manifest_parameter_names = { for key, manifest in aws_ssm_parameter.guest_manifest : key => manifest.name }
  }
}
