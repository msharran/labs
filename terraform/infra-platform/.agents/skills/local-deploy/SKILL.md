---
name: local-deploy
description: Deploy, inspect, or validate the CuratedEc2 Terraform template locally with Make and Floci. Use for emulator work only, never for live AWS.
---

# Local CuratedEc2 deployment

Load this file from `terraform/infra-platform/.agents/skills/local-deploy/SKILL.md` for local deployment. Run commands from `terraform/infra-platform/`.

## Scope and startup

- Use only `http://127.0.0.1:14566`, emulator account `000000000000`, and dummy `test` / `test` credentials. Do not make live AWS requests or use real profiles or credentials.
- Always pass `MODE=floci` and an explicit `OVERLAY` to Make. The wrapper defaults to live AWS if `MODE` is omitted. Do not bypass the wrapper with direct Terraform or AWS CLI commands.
- Use Terraform 1.10 or later (before 2.0), Python 3.11 or later, Make, Docker Compose, and `uv`. The Compose service pins Floci 2.7.0 and mounts the Docker socket. Start it only if the image is trusted. Do not recreate a running container without approval; its state can be lost.

```sh
docker compose -p curated-ec2-floci -f tests/floci/compose.yaml up -d
uv run tests/floci/bootstrap.py --configure-profiles
```

Use `--configure-profiles` on first setup. It appends missing entries to `~/.aws/config`, refuses conflicting entries, and leaves `~/.aws/credentials` untouched. If a conflict occurs, stop and report it. Do not replace profiles. On later runs use `uv run tests/floci/bootstrap.py` to prepare the bucket and network fixtures.

| Overlay | Region | Catalog fixture | Workload profile |
| --- | --- | --- | --- |
| `dev-east` | `us-east-1` | `t3.small`, x86_64 | `floci-curated-ec2-dev-east` |
| `stage-west` | `us-west-2` | `t4g.small`, arm64 | `floci-curated-ec2-stage-west` |

The state profile is `floci-curated-ec2-state` in `us-east-1`. If bootstrap or endpoint checks fail, stop. Do not fall back to AWS.

## Check, deploy, and inspect

Use the requested overlay throughout. Substitute `stage-west` in all commands if selected.

```sh
make check  MODE=floci OVERLAY=dev-east
make init   MODE=floci OVERLAY=dev-east
make plan   MODE=floci OVERLAY=dev-east
```

Review the saved plan with the user and wait for confirmation. Do not set `CONFIRM=1` to bypass the prompt. After approval, run:

```sh
make apply  MODE=floci OVERLAY=dev-east
make status MODE=floci OVERLAY=dev-east
```

The S3 backend uses the versioned `curated-ec2-local-state` bucket, lockfiles, the `default` workspace, and `templates/curated-ec2/<overlay>.tfstate`. The wrapper keeps the generated root, backend binding, and saved plan under `.work/floci/<overlay>/`. Do not publish saved plans. If inputs change, run `init` and `plan` again. If the backend binding changes, stop instead of deleting state or forcing migration.

The deploy uses the real Terraform template and modules. A catalog override in the generated root replaces discovery because Floci lacks ENA and boot-mode metadata and returns nonstandard AMI IDs. `make check` exercises the AWS discovery path separately with mocks. Floci status does not establish guest readiness or verify real AWS behavior.

## Local destruction requires approval

Get explicit user approval before any deletion or replacement, including a regular plan with delete actions. This also applies to resets that remove local state or fixtures. Do not remove the Compose service, bucket, or `.work/` as a cleanup shortcut.

If the user requests an overlay teardown, run `make plan MODE=floci OVERLAY=dev-east DESTROY=1` (or use `stage-west`). Show the proposed deletions and obtain explicit user approval for that saved plan. Then run `make destroy MODE=floci OVERLAY=dev-east`, using the same overlay as the plan. This applies the saved plan and always prompts, even with `CONFIRM=1`. Do not use `make apply` for a destroy plan.

For EBS deletes or replacements on either path, verify backups. Pass `APPROVE_DISK_DELETES` only for the exact Terraform addresses the guard reports and the user approves.

After both overlays apply, run `uv run tests/floci/verify_deploy.py` to check their resources and state without changing them. The separate `uv run tests/floci/verify.py` API probe creates and deletes temporary fixtures. Run that probe only with user approval for the cleanup.
