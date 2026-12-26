# CuratedEc2

Deploy named EC2 instances with Terraform on an existing VPC and subnet. Start with the [architecture](docs/spec/index.html) or the [verification checklist](docs/spec/verification.html).

The overlay supplies native Terraform values. The common base provides the provider and S3 backend configuration. The `templates/curated-ec2/` root selects an AMI and instance type and owns the SSM instance profile and guest setup. Reusable modules manage EC2 with a private primary ENI, EBS volumes and attachments, and security groups and rules.

## Review guide

- **Overlay inputs:** Compare [dev-east](deploy/overlays/curated-ec2/dev-east/terraform.tfvars) and [stage-west](deploy/overlays/curated-ec2/stage-west/terraform.tfvars) to see how one template targets different regions and architectures.
- **Terraform structure:** Trace the [template root](templates/curated-ec2/main.tf) into the reusable [EC2](modules/ec2/), [EBS](modules/ebs/), and [security group](modules/security-group/) modules.
- **Selection and guest setup:** See [AMI and instance type selection](docs/spec/selection.html) for fallback behavior and why an AZ offering does not guarantee launch capacity. See [guest configuration](templates/curated-ec2/guest/README.md) for SSM-driven setup, disk mounts, and guest metrics.
- **Saved plans and state:** See the [deployment safeguards](docs/spec/deployment.html#contract) for overlay-specific S3 state keys, locking, saved-plan checks, and confirmation for data-disk deletes or replacements.
- **Recorded tests and emulator limits:** See the [local results and gaps](docs/spec/verification.html#proof) for mock tests, guest fixtures, and both Floci deployments. Floci checks resource configuration and state, not live AWS capacity, IAM enforcement, SSM execution, post-reboot mounts, or metric delivery.

## Deploy

Run the commands from `terraform/infra-platform/`. Use Terraform 1.10 or later (before 2.0), Python 3.11 or later, and Make.

### Local deployment with Floci

[Floci](https://floci.io/aws/#quickstart) emulates AWS at `http://127.0.0.1:14566`. Use Docker Compose and `uv`. For a coding agent, load the repository skill at [`.agents/skills/local-deploy/SKILL.md`](.agents/skills/local-deploy/SKILL.md). No Pi configuration change is necessary.

```sh
docker compose -p curated-ec2-floci -f tests/floci/compose.yaml up -d
uv run tests/floci/bootstrap.py --configure-profiles
```

On first use, `--configure-profiles` appends only missing Floci profiles to `~/.aws/config`. It refuses to overwrite conflicting entries and does not modify `~/.aws/credentials`. The profiles use dummy `test` / `test` credentials. On subsequent runs, use `uv run tests/floci/bootstrap.py` to prepare the versioned state bucket and network fixtures.

![Three Floci profiles in ~/.aws/config with loopback endpoints and dummy test credentials](docs/assets/floci-aws-profiles.png)

Select `dev-east` (`us-east-1`, x86_64) or `stage-west` (`us-west-2`, arm64). Keep `MODE=floci` and the same overlay on every command. Review the saved plan before confirming `apply`.

```sh
make check  OVERLAY=dev-east MODE=floci
make init   OVERLAY=dev-east MODE=floci
make plan   OVERLAY=dev-east MODE=floci
make apply  OVERLAY=dev-east MODE=floci
make status OVERLAY=dev-east MODE=floci
```

Floci stores state in `curated-ec2-local-state`, with one key (`templates/curated-ec2/<name>.tfstate`) per overlay. The wrapper keeps saved plans and generated files under `.work/floci/<name>/`. Keep saved plans private and obtain explicit approval before deleting or replacing local resources.

The local workflow uses the real Terraform template and modules with an isolated catalog override. Floci omits ENA and boot-mode metadata and returns nonstandard AMI IDs. `make check` tests the AWS discovery path separately with mocks. After both overlays apply, run `uv run tests/floci/verify_deploy.py` to verify their resources and state. The separate `uv run tests/floci/verify.py` probe creates and deletes temporary resources to check emulator APIs.

The Compose setup pins Floci 2.7.0 and mounts the Docker socket. Run it only with a trusted image. Removing or recreating the container can discard emulator state. Floci cannot verify AWS capacity, IAM enforcement, SSM readiness, NVMe mounts, or metric delivery.

### AWS deployment

Use AWS CLI v2. From this project directory:

1. Copy `deploy/base/backend.s3.hcl.example` to `deploy/base/backend.s3.hcl`. Set an existing versioned bucket, its region, and the backend profile. Keep `use_lockfile = true`.
2. Select `dev-east` or `stage-west`. Replace the example values in `deploy/overlays/curated-ec2/<name>/terraform.tfvars` with the target profile, account, region, VPC and subnet. Set the instance, disk and security group values using the [input contract](docs/spec/instance.html#interface).
3. Run the commands below. Omit `MODE` for AWS. Use the same overlay throughout.

```sh
make check  OVERLAY=stage-west
make init   OVERLAY=stage-west
make plan   OVERLAY=stage-west
make apply  OVERLAY=stage-west
make status OVERLAY=stage-west
```

Each overlay uses the `default` workspace and `templates/curated-ec2/<name>.tfstate` in the shared bucket. The wrapper assembles the root and binds the saved plan to its inputs under `.work/`. Keep saved plans private. Review the exact plan and confirm before apply. For data-volume deletes or replacements, confirm the exact addresses reported by the guard and verify backups first. See the [deployment contract](docs/spec/deployment.html#commands).

Bake SSM Agent, Ansible, and `ansible.posix` into custom AL2023 AMIs. The stock Amazon Linux 2023 image can install Ansible from its package repository. See the [guest file layout](templates/curated-ec2/guest/README.md).

Apply success does not establish guest readiness. Check SSM status, mounts, and CloudWatch data points separately. The template enables EC2 detailed monitoring and uses separate guest metrics for memory and disk usage.
