# Testing and evidence

**Recorded:** 11 Terraform mock cases, 10 selection unit tests, 6 saved-plan wrapper tests, and 17 Ansible validation fixtures passed. Both example overlays applied to Floci 2.7.0. Repeat plans, including after the project directory moved, had no changes. No live AWS acceptance run was performed.

Use this page to distinguish a test result from a proposed check. The [verification checklist](spec/verification.html) groups the same evidence by deployment behavior and evaluation criteria.

## Automated checks without AWS

From `terraform/infra-platform/`, run:

```sh
make check
ansible-playbook -i localhost, --syntax-check templates/curated-ec2/guest/playbook.yaml
ansible-playbook -i localhost, templates/curated-ec2/tests/guest-unit.yaml
```

`make check` checks formatting, assembles a temporary root, and runs `terraform init -backend=false`, validation, Terraform tests, and Python unit tests. It makes no AWS API calls. A fresh Terraform install may need registry access to fetch providers; use a provider mirror for offline runs. Guest checks used Ansible core 2.15 with `ansible.posix` available. Only syntax-check the production playbook on an operator machine.

| Test source | Verified behavior |
| --- | --- |
| [Selection mock plans](../templates/curated-ec2/tests/selection.tftest.hcl) · **7** | x86_64 and arm64 defaults; `amd64` normalization; custom AMI miss; preferred type absent or skipped; alternate type; no offers or usable metadata; invalid default; pinned pair. The multi-instance plan also checks stable names, SG references, and disk slot/mount defaults. |
| [Validation mock plans](../templates/curated-ec2/tests/validation.tftest.hcl) · **4** | Reject an unknown SG, a duplicate disk slot, overlapping mount paths, and a subnet in the wrong VPC. |
| [Selection lookup unit tests](../templates/curated-ec2/tests/test_selection_lookup.py) · **10** | Mock the AWS CLI subprocess. Check exact custom lookup without an owner filter; empty and unavailable results; incompatible or conflicting images; missing or unusable type metadata; API failure; wrong account; and rejection of CLI v1. A lookup error is not treated as a miss. |
| [Saved-plan wrapper unit tests](../tests/test_deploy.py) · **6** | Mock Terraform and AWS CLI subprocesses. Check plan-type routing, exact disk approvals, mandatory destroy confirmation, backend and target checks, stale inputs or plan bytes, and cleanup after failed planning or execution. The success case calls `terraform apply` only on the reviewed file. |
| [Ansible guest fixtures](../templates/curated-ec2/tests/guest-unit.yaml) · **17** | Nine manifest cases check diskless instances, disjoint paths, wrong schema or identity, invalid devices, traversal, and duplicate or overlapping targets. Eight synthetic mount-table cases check empty or correct mounts and reject a wrong/shared device, read-only mounts, subdirectory binds, and parent/child mounts. |

The guest test recap was `failed=0` and `changed=0`. The harness caught 13 deliberately rejected fixtures. It did not format, mount, edit `/etc/fstab`, or contact AWS.

## Floci deployments and readback

| Overlay | Region and catalog fixture | Observed deployment |
| --- | --- | --- |
| `dev-east` | `us-east-1`, x86_64 `t3.small` | `api` with two SGs and two data disks; `worker` with one SG and no data disks |
| `stage-west` | `us-west-2`, arm64 `t4g.small` | `api` with one SG and no data disks |

The three configured profiles returned the emulator account in STS checks. Both overlays use `templates/curated-ec2/<overlay>.tfstate` in the same versioned local bucket. The verifier reads separate state lineages and checks that the instance IDs do not overlap.

```sh
# Requires both overlays already applied. Reads local API state; no deployment changes.
uv run tests/floci/verify_deploy.py
make status MODE=floci OVERLAY=dev-east
make status MODE=floci OVERLAY=stage-west
```

[The deployment verifier](../tests/floci/verify_deploy.py) checked all three **running instances**, device-index-zero ENIs with the assigned SGs, no public IPv4 address, required IMDSv2 tokens, encrypted root disks, EC2 monitoring set to `enabled`, and the expected IAM profiles. It compared the SG rule definitions. It verified the east `api` attachments: **8 GiB gp3** at the manifest path `/mnt/cache` and **16 GiB gp2** at `/mnt/app-data`. It read back both SSM documents, association targets and schedules, and three per-instance manifests. The paths came from manifests, not mounted filesystems. `make status` reported all nodes as `unregistered` and returned nonzero.

### Replay in a disposable emulator — creates resources

Follow the [Floci setup in the README](../README.md#local-deployment-with-floci). Keep `MODE=floci` on every deploy command. Do not recreate a running container with state you need. Review each saved plan before you confirm apply.

```sh
# Repeat for stage-west after dev-east.
make init  MODE=floci OVERLAY=dev-east
make plan  MODE=floci OVERLAY=dev-east
make apply MODE=floci OVERLAY=dev-east
make plan  MODE=floci OVERLAY=dev-east  # Expect No changes after apply.
```

The independent [`uv run tests/floci/verify.py`](../tests/floci/verify.py) API probe also passed in both regions. It creates and cleans up temporary EC2, networking, EBS, IAM, and SSM resources, and tests S3 versioning and conditional lock create/read/delete. It does not use the deployed instances or state keys. Run it only when temporary creates and deletes are approved. `RunInstances` accepted detailed monitoring, but Floci reported it disabled until a separate `MonitorInstances` call. The actual deployments read back `enabled`.

### Recorded workflow probes — not part of the automated suite

These are prior observations, not results from a run of the new `make destroy` target. Rerun probes only against disposable state. Use `MODE=floci` throughout. For negative probes, leave `CONFIRM` unset unless the probe tests the override. Do not confirm execution. Check the rejection message, not just the exit code.

| Probe | What was done and observed |
| --- | --- |
| State lock contention | Put a conditional lock at the west overlay's actual `.tfstate.tflock` key, then ran `make plan`. Terraform failed to acquire the lock. Removed only the object version created for the probe. |
| Changed inputs | Saved a plan, then changed the overlay values before `apply`. The wrapper required a fresh `init` and rejected the apply. |
| Cross-overlay plan | Copied the west plan over the east plan without changing the east receipt. The wrapper rejected the saved plan fingerprint. |
| Unapproved EBS deletion | Before the dedicated destroy target, generated an east destroy plan (`DESTROY=1`) and attempted `make apply` without `APPROVE_DISK_DELETES`. The guard required the exact data-volume addresses; no delete ran. |
| Wrong target | Changed the Floci fixture's `vpc_id` but kept its subnet. The Terraform subnet/VPC check failed. |
| Stable resource keys | Reversed the east disk map order: no-op plan. Added `api:audit` (1 GiB gp3, slot 2): only a new volume and attachment plus one manifest update. Existing disks stayed unchanged in the plan. The added disk plan was not applied. |
| Directory move | Re-initialized and planned both overlays from `terraform/infra-platform/` against their existing Floci state. Both were no-ops. |

### Dedicated teardown target — recorded rejection checks

The `dev-east` Floci run rejected all three cases below. The state object kept the same version and contents. The readback verifier still passed for both overlays. No teardown was applied. The wrapper unit tests cover the successful dispatch and the mandatory prompt without deleting resources.

To reproduce the rejection checks on disposable Floci state, keep `DESTROY`, `CONFIRM`, and `APPROVE_DISK_DELETES` unset in your shell. The input redirections prevent confirmation even if a guard reaches the prompt.

```sh
make init    MODE=floci OVERLAY=dev-east
make plan    MODE=floci OVERLAY=dev-east
make destroy MODE=floci OVERLAY=dev-east </dev/null  # Reject a regular plan.
make plan    MODE=floci OVERLAY=dev-east DESTROY=1
make apply   MODE=floci OVERLAY=dev-east </dev/null  # Reject a teardown plan.
make destroy MODE=floci OVERLAY=dev-east </dev/null  # Reject missing disk approvals.
make plan    MODE=floci OVERLAY=dev-east              # Restore a regular plan.
uv run tests/floci/verify_deploy.py
```

## Emulator limits and live follow-up

- **Selection:** Floci lacks required ENA and boot-mode metadata and uses nonstandard AMI IDs. Local mode supplies catalog fixtures. Mock tests cover selection; they do not prove live AWS AMI access or launch capacity.
- **SSM:** Floci did not return a usable document version. Terraform now publishes a content-named document and references version `1`. The local override ignores missing `DocumentFormat` readback. This verifies control-plane setup, not IAM enforcement or successful SSM execution.
- **Guest and telemetry:** Still verify real Nitro volume discovery, UUID mounts after reboot, persisted data, SSM status, and EC2 and guest metric delivery on AWS. A configured mount path or monitoring flag does not prove runtime behavior.

Do not publish raw Terraform state or saved plans. This page records how to reproduce the checks without depending on local logs.
