# CuratedEc2 guest setup

`../guest.tf` creates one SSM association per overlay. It packages this directory’s YAML files in an immutable SSM Command document. SSM invokes `run.sh.tftpl` on each matching Linux instance.

| File | Purpose |
| --- | --- |
| `run.sh.tftpl` | Locks the host, prepares a private workspace, and invokes Ansible locally. Stock AL2023 can install the `ansible` RPM when it is missing. |
| `playbook.yaml` | Checks AL2023, reads the instance manifest through IMDSv2 and SSM, and coordinates tasks. |
| `tasks/manifest.yaml` | Rejects invalid disk identities and mount paths. |
| `tasks/mount.yaml` | Resolves each Nitro EBS device, formats only a verified blank disk, and persists it by UUID. |
| `tasks/{guard,live,probe,fstab}.yaml` | Check device identity, conflicts, filesystem signatures, and persisted mounts before changes. |
| `tasks/metrics.yaml` | Reconciles CloudWatch Agent for memory, root usage, and verified data mounts. |
| `status.py` | Runs on the operator’s machine via `make status`. It never runs on an instance. |

Bake SSM Agent, Ansible with `ansible.posix`, and AWS CLI v2 into custom AL2023 AMIs. These images also need the standard Linux storage tools. Enable SSM Agent at boot. See the [custom AMI build and qualification guide](../../../docs/custom-ami.md). Stock AL2023 needs network access to its package repositories if Ansible or CloudWatch Agent must be installed.

Terraform apply does not wait for guest readiness. Run `make status` with the same overlay and mode. A successful SSM result does not prove data persisted after reboot or that CloudWatch received metrics.
