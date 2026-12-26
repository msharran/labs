# Infra Platform

Infra Platform contains reusable Terraform modules and deployment templates. Its EC2 template, **CuratedEc2**, provisions named, private EC2 instances in an existing AWS VPC and subnet. It selects an AMI and instance type, configures security groups and EBS volumes, and uses Systems Manager (SSM) for guest setup. It does not create the VPC or subnet.

Start with [Deploy](#deploy) to try the stack locally with Floci or deploy it to AWS. For design details, see the [architecture](docs/spec/index.html) and [verification checklist](docs/spec/verification.html).

## Repository layout

An overlay supplies values, a template defines a complete stack, and modules own individual resources. The common base supplies provider and backend configuration.

| Path | What belongs there |
| --- | --- |
| [`modules/`](modules/) | Reusable Terraform child modules. [EC2](modules/ec2/) manages the instance and its private primary network interface. [EBS](modules/ebs/) manages volumes and attachments. [Security group](modules/security-group/) manages groups and rules. |
| [`templates/curated-ec2/`](templates/curated-ec2/main.tf) | The stack-specific Terraform root. It calls the modules, selects the AMI and instance type, and owns the SSM instance profile and guest setup. See [selection and fallback](docs/spec/selection.html) and [guest configuration](templates/curated-ec2/guest/README.md). An Availability Zone offering does not guarantee launch capacity. |
| [`deploy/base/`](deploy/base/) | Common configuration copied into the generated root: the AWS provider, S3 backend declaration, and provider lock file. This folder also holds the mode-specific backend settings used at init. |
| [`deploy/overlays/curated-ec2/`](deploy/overlays/curated-ec2/) | Values for a deployment target, not Terraform resource definitions. Compare [dev-east](deploy/overlays/curated-ec2/dev-east/terraform.tfvars) (`us-east-1`, x86_64) and [stage-west](deploy/overlays/curated-ec2/stage-west/terraform.tfvars) (`us-west-2`, arm64). |
| [`scripts/`](scripts/) | The helper behind the [Make targets](Makefile). It prepares a working directory, saves a Terraform plan, and checks that exact plan before apply. Start with the template and modules above to review the resources. |
| [`tests/floci/`](tests/floci/) and [template tests](templates/curated-ec2/tests/) | Emulator setup and verification, plus mock Terraform tests and guest fixtures. |
| [`docs/`](docs/) | The design specification, verification results, and supporting images. |
| [`.agents/`](.agents/) | Instructions for coding agents that run the local emulator workflow. |

## Generated working directory and state

`make init` assembles the template and common base into a generated root, with a copy of the child modules alongside the template tree. The overlay stays in `deploy/overlays/` and the wrapper passes its `terraform.tfvars` to Terraform at plan time.

Each `MODE` (`aws` by default, or `floci`) and `OVERLAY` pair has its own generated directory. For example, `aws/stage-west` and `floci/stage-west` use separate directories:

```text
.work/<mode>/<overlay>/
├── build/
│   ├── templates/curated-ec2/   # Terraform runs here
│   └── modules/                 # Copies of the child modules
├── tf-data/                     # TF_DATA_DIR: local Terraform metadata
├── backend.json                 # Recorded backend binding
├── initialized                  # Source and build fingerprints from init
├── run.lock                     # Serializes commands for this pair
├── reviewed.tfplan              # Saved plan
└── reviewed.json                # Plan and input fingerprints
```

Floci bootstrap also writes `network.tfvars.json` and `catalog.json` in that pair's directory.

A generated working directory is a filesystem path, not a Terraform workspace. The wrapper always sets `TF_WORKSPACE=default`. Remote state is separate from `.work/`: each mode uses its own backend settings, and overlays in that mode share a versioned S3 bucket with locking enabled. The wrapper derives one key per overlay: `templates/curated-ec2/<overlay>.tfstate`. The same overlay name uses the same key string in either mode, but AWS and Floci use separate backends.

### Saved plan lifecycle

1. `make init` discards any previous plan, rebuilds the root, and initializes the selected backend. It does not migrate state if the backend binding changes.
2. `make plan` replaces the previous plan with `reviewed.tfplan` and records fingerprints of the inputs, generated build, and plan file. Keep saved plans private: they can contain sensitive values.
3. `make apply` checks those fingerprints and the target, displays the exact plan, and applies only that file after confirmation. It does not replan. If inputs or configuration change, run `make init` and `make plan` again.
4. The wrapper removes the plan and its receipt after the confirmation and apply stage, even if confirmation is declined or Terraform apply fails. Errors before that stage can leave the files in place.

For data-volume deletes or replacements, verify backups and approve the exact Terraform addresses reported by the guard. See the [deployment commands and behavior](docs/spec/deployment.html#commands) and [state safeguards](docs/spec/deployment.html#contract).

## Deploy

Run the commands from `terraform/infra-platform/`. Use Terraform 1.10 or later (before 2.0), Python 3.11 or later, and Make.

### Local deployment with Floci

[Floci](https://floci.io/aws/#quickstart) emulates AWS at `http://127.0.0.1:14566`. Use Docker Compose and `uv`. For coding agent instructions, see the [local deployment skill](.agents/skills/local-deploy/SKILL.md).

```sh
docker compose -p curated-ec2-floci -f tests/floci/compose.yaml up -d
uv run tests/floci/bootstrap.py --configure-profiles
```

On first use, `--configure-profiles` appends only missing Floci profiles to `~/.aws/config`. It refuses to overwrite conflicting entries and does not modify `~/.aws/credentials`. The profiles use dummy `test` / `test` credentials. On subsequent runs, use `uv run tests/floci/bootstrap.py` to prepare the versioned state bucket and network fixtures.

![Three Floci profiles in ~/.aws/config with loopback endpoints and dummy test credentials](docs/assets/floci-aws-profiles.png)

Select `dev-east` or `stage-west`. Keep `MODE=floci` and the same overlay on every deployment command. Review the saved plan before confirming `apply`.

```sh
make check  OVERLAY=dev-east MODE=floci
make init   OVERLAY=dev-east MODE=floci
make plan   OVERLAY=dev-east MODE=floci
make apply  OVERLAY=dev-east MODE=floci
make status OVERLAY=dev-east MODE=floci
```

Floci uses the `curated-ec2-local-state` bucket. Obtain explicit approval before deleting or replacing local resources.

The local workflow uses the real Terraform template and modules with an isolated catalog override. Floci omits ENA and boot-mode metadata and returns nonstandard AMI IDs. `make check` tests the AWS discovery path separately with mocks. After both overlays apply, run `uv run tests/floci/verify_deploy.py` to verify their resources and state. The separate `uv run tests/floci/verify.py` probe creates and deletes temporary resources to check emulator APIs.

The Compose setup pins Floci 2.7.0 and mounts the Docker socket. Run it only with a trusted image. Removing or recreating the container can discard emulator state.

See [recorded results and gaps](docs/spec/verification.html#proof) for mock tests, guest fixtures, and both Floci deployments. For exact coverage and replay commands, see the [test evidence handoff](docs/testing.md). Floci checks resource configuration and state. It cannot verify live AWS capacity, IAM enforcement, SSM execution or readiness, NVMe or post-reboot mounts, or metric delivery.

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

To use your own image, follow [Build a custom AMI for CuratedEc2](docs/custom-ami.md). The stock Amazon Linux 2023 image can install Ansible from its package repository. See the [guest file layout](templates/curated-ec2/guest/README.md).

Apply success does not establish guest readiness. Check SSM status, mounts, and CloudWatch data points separately. The template enables EC2 detailed monitoring and uses separate guest metrics for memory and disk usage.
