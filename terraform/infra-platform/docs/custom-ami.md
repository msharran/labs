# Build a custom AMI for CuratedEc2

Start with the full Amazon Linux 2023 (AL2023) AMI. Build and test a separate image for each architecture you use: `x86_64` or `arm64` (`aarch64` in Linux).

AL2023 is CuratedEc2’s operational standard, not an AWS requirement for custom AMIs. The current [guest playbook](../templates/curated-ec2/guest/playbook.yaml) rejects other distributions before it reconciles disks or metrics.

## 1. Launch a clean builder

- Use AWS CLI v2 on your workstation and a dedicated build profile. Confirm its account and region before launch or capture. Give the operator permissions to launch and inspect the builder, start an SSM session, stop the instance, and create and inspect the AMI and its snapshot. Include permission to pass the builder role and use the KMS key if applicable.
- Use an existing subnet and a Nitro instance type of the target architecture. Launch from the Amazon-owned, EBS-backed full AL2023 AMI resolved below. Attach only the root EBS volume. Do not use a workload instance or attach any data volumes.
- In the [EC2 launch wizard](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-launch-instance-wizard.html), enable the metadata endpoint and select **V2 only (token required)**. Attach an EC2 instance profile with [`AmazonSSMManagedInstanceCore`](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/AmazonSSMManagedInstanceCore.html). Use this profile, not static AWS credentials or hybrid SSM registration. Do not add an SSH key pair, inbound SSH, or workload user data.
- Use the **Session Manager** tab under **Connect** after the builder is online in Systems Manager. See [Session Manager prerequisites](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-prerequisites.html) for operator and instance access. Stock AL2023 normally includes SSM Agent. If the session does not open, check the stock image, instance profile, and network before proceeding.

On the workstation, replace the example values. Verify the account before using the returned AMI ID in the launch wizard. The [AL2023 public parameter](https://docs.aws.amazon.com/linux/al2023/ug/ec2.html) is regional.

```sh
set -eu
BUILD_PROFILE='example-ami-builder'
REGION='us-east-1'
BUILD_ACCOUNT='123456789012'
ARCH='x86_64' # or arm64

build_aws() { aws --profile "$BUILD_PROFILE" --region "$REGION" --no-cli-pager "$@"; }
test "$(build_aws sts get-caller-identity --query Account --output text)" = "$BUILD_ACCOUNT"
BASE_AMI=$(build_aws ssm get-parameter \
  --name "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-${ARCH}" \
  --query Parameter.Value --output text)
printf 'Region: %s, base AMI: %s\n' "$REGION" "$BASE_AMI"
```

### Network prerequisites

| Access | Where and why |
| --- | --- |
| Local IMDSv2 at `169.254.169.254` | Builder and workload. Do not proxy this address. CuratedEc2 requires tokens and uses metadata for instance identity and profile credentials. |
| DNS and TCP 443 to regional `ssm` and `ssmmessages` | Builder and workload. These endpoints support Systems Manager, Session Manager, and the guest’s Parameter Store manifest read. See [SSM endpoints](https://docs.aws.amazon.com/systems-manager/latest/userguide/setup-create-vpc.html). Use `ec2messages` only if needed for a legacy agent in a region that supports it. |
| DNS and TCP 443 to regional `monitoring` | Workload. CloudWatch Agent sends metrics here. See the [CloudWatch VPC endpoint](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch-and-interface-VPC.html). |
| AL2023 package repositories | Builder. Also required on the workload if you omit CloudWatch Agent. Permit any necessary S3 access for the repositories or SSM features you use. If you install a collection separately, allow access to its approved source on the builder. |

Use working DNS, a synchronized clock, trusted CA certificates, and outbound routes or VPC endpoints. For interface endpoints, enable private DNS and allow inbound TCP 443 on their security groups from the instances. The [template](../templates/curated-ec2/guest.tf) creates the workload instance profile for SSM, scoped manifest reads, and `CWAgent` metric writes. It does not create the network endpoints.

## 2. Install and verify the guest dependencies

In the builder’s Session Manager shell, run `sudo -i`. Use the AL2023 package repository for the selected release; see the [AWS package list](https://docs.aws.amazon.com/linux/al2023/release-notes/all-packages-AL2023.10.html). Record the source AMI and installed package and collection versions for repeat builds. AL2023 uses [versioned repositories](https://docs.aws.amazon.com/linux/al2023/ug/deterministic-upgrades.html).

```sh
set -eu
dnf install -y amazon-ssm-agent awscli-2 ansible util-linux e2fsprogs diffutils
systemctl enable --now amazon-ssm-agent

# Optional: omit these two commands only if the workload can install the package at runtime.
dnf install -y amazon-cloudwatch-agent
systemctl disable --now amazon-cloudwatch-agent
```

The full AL2023 image supplies Python, `curl`, and the standard core utilities. Keep systemd, the stock Nitro ENA and NVMe support, and the normal root `/etc/fstab` entries. The storage tasks use `lsblk`, `findmnt`, `blkid`, `wipefs`, `mount`, `umount`, `mkfs.ext4`, and `cmp`. The wrapper also needs tools such as `flock`, `timeout`, and `base64`.

Keep CloudWatch Agent unconfigured and stopped. Do not add an agent JSON file or configuration fragments. The guest playbook rejects unmanaged configuration and creates its own at runtime. If the package is absent, the playbook installs it using `dnf`.

Check the collection in the same root context that SSM uses. The `ansible` RPM can already include `ansible.posix`. If the check fails, install an approved version compatible with the installed `ansible-core` and supporting `ansible.posix.mount` with `state: ephemeral`. Install it in a system collection path, not in the session user’s home.

```sh
ansible-doc -t module ansible.posix.mount
# Only if the module is missing; replace the placeholder before running:
# ansible-galaxy collection install 'ansible.posix:<compatible-version>' -p /usr/share/ansible/collections
```

Verify the system before capture. Expect the selected Linux architecture and an `aws-cli/2.x` version. Check that `lsblk` shows only the root EBS disk and its partitions.

```sh
set -eu
. /etc/os-release
test "$ID" = amzn && test "$VERSION_ID" = 2023 || exit 1
uname -m
systemctl is-enabled amazon-ssm-agent
systemctl is-active amazon-ssm-agent
aws --version | grep '^aws-cli/2\.'
ansible-playbook --version
ansible-galaxy collection list ansible.posix
ansible-doc -t module ansible.posix.mount >/dev/null
for cmd in python3 flock timeout base64 cmp realpath lsblk findmnt blkid wipefs mount umount mkfs.ext4; do
  command -v "$cmd" >/dev/null
done
lsblk -o NAME,TYPE,MODEL,SERIAL,MOUNTPOINTS
findmnt --mountpoint /

# Read the identity document without printing the token or credentials.
IMDS='http://169.254.169.254/latest'
TOKEN=$(curl -fsS --noproxy '*' --max-time 5 -X PUT \
  -H 'X-aws-ec2-metadata-token-ttl-seconds: 60' "$IMDS/api/token")
curl -fsS --noproxy '*' --max-time 5 -o /dev/null \
  -H "X-aws-ec2-metadata-token: $TOKEN" "$IMDS/dynamic/instance-identity/document"
unset TOKEN
```

## 3. Capture only the root volume

Check the whole root filesystem, not just the installation directory. Remove builder-only accounts, access grants, SSH keys, and test mount entries. Do not capture credentials, tokens, logs or shell history with secrets, private data, or a guest manifest. Clear the builder’s cloud-init state with `sudo cloud-init clean --logs` before shutdown. Keep the stock first-boot setup so each clone gets its own identity and host keys. Use a new clean builder if you cannot verify that the filesystem is clean.

On the workstation, use the same shell and `build_aws` function from step 1. Replace these values and inspect the builder first. Confirm the source AMI, architecture, `HttpTokens: required`, and that the only mapping is the root EBS volume.

```sh
BUILDER_ID='i-0123456789abcdef0'
AMI_NAME="curated-ec2-al2023-${ARCH}-YYYYMMDD-01"

build_aws ec2 describe-instances --instance-ids "$BUILDER_ID" \
  --query 'Reservations[].Instances[].{Id:InstanceId,Base:ImageId,Arch:Architecture,State:State.Name,Root:RootDeviceName,Volumes:BlockDeviceMappings,Metadata:MetadataOptions}'
```

Exit the builder session after verification and cleanup. Stop the builder before capture for a consistent root snapshot. Do not use `--no-reboot` to capture a running builder. AWS can capture additional attached volumes, which is why this recipe uses a root-only source. See [Create an EBS-backed AMI](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/creating-an-ami-ebs.html).

```sh
build_aws ec2 stop-instances --instance-ids "$BUILDER_ID"
build_aws ec2 wait instance-stopped --instance-ids "$BUILDER_ID"
AMI_ID=$(build_aws ec2 create-image --instance-id "$BUILDER_ID" \
  --name "$AMI_NAME" --query ImageId --output text)
printf 'Custom AMI: %s (%s)\n' "$AMI_ID" "$REGION"
build_aws ec2 wait image-available --image-ids "$AMI_ID"
build_aws ec2 describe-images --image-ids "$AMI_ID" \
  --query 'Images[].{Id:ImageId,State:State,Arch:Architecture,Root:RootDeviceType,Virtualization:VirtualizationType,ENA:EnaSupport,BootMode:BootMode,RootDevice:RootDeviceName,Devices:BlockDeviceMappings}'
```

Expect `available`, the requested architecture, `ebs`, `hvm`, ENA support, a compatible boot mode, and one root snapshot mapping. Retain the stock boot mode; the [selector](spec/selection.html) checks it against the tier. If the waiter times out, inspect the image state before retrying. Keep the image private. For another account, [grant private launch permissions](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/sharingamis-explicit.html). For another region, [copy the AMI](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/CopyingAMIs.html) and use the new regional ID. Verify access with the workload profile, including any required KMS key permissions.

## 4. Select and qualify the image

In `deploy/overlays/curated-ec2/<name>/terraform.tfvars`, set `custom_ami.ami_id` on the intended instance. Keep the declared architecture and size tier. Merge this example into the existing `instances` map:

```hcl
instances = {
  app = {
    arch = "x86_64"
    size = "small"
    custom_ami = {
      ami_id = "ami-0123456789abcdef0"
    }
  }
}
```

Without `selection_pin`, a visible, available, compatible custom AMI takes priority. An omitted, invisible, or unavailable custom AMI falls back to stock AL2023 for the same region and architecture. Invalid inputs, known incompatibilities, and denied reads fail rather than fall back. Instance-type selection stays within the declared tier and subnet Availability Zone. If no eligible type remains for the selected AMI, planning fails; it does not change the tier or try the stock AMI instead. A `selection_pin` bypasses AMI discovery, so do not use one to qualify this path.

1. **Metadata pass:** Follow the [AWS deployment workflow](../README.md#aws-deployment) through `make init` and `make plan`. Confirm the planned `selection` output contains your exact AMI ID, not the fallback. Metadata does not verify boot, launch capacity, or guest compatibility.
2. **Live smoke test:** Apply the reviewed plan in a disposable AWS overlay. Declare a blank test data volume with mount path `/mnt/ami-smoke`. Run `make status` with the same overlay. Confirm SSM is online and the guest association succeeds. On the instance, check the exact mount with `findmnt --mountpoint /mnt/ami-smoke` and match its UUID and NVMe serial to the expected volume. Write a test file, reboot, and verify the same mount and file. In CloudWatch, verify fresh `CWAgent` memory and disk datapoints for the instance, including `/` and the test mount. A successful apply or association does not establish these results. Floci cannot replace this smoke test.

For other Linux distributions, add a distribution-specific guest bootstrap path, supported image selection, and live qualification first. For other operating systems, also provide the OS-specific SSM command, storage, and telemetry setup. Neither is supported today. Passing metadata checks alone does not add OS support.
