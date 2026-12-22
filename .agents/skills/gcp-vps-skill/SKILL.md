---
name: gcp-vps-skill
description: >-
  Manage personal Google Cloud Compute Engine VPS instances with cost-safe guardrails via a zero-dependency Python controller wrapping the official `gcloud` CLI. Use when the user wants to provision a GCP VPS using monthly Google One / Google Cloud credits, estimate monthly spend, start/stop or switch VM regions safely, attach native Compute Engine Instance Schedules (auto start/stop), or audit a GCP project for billing traps (Premium network tier, unused static IPv4s, non-standard disks, or multiple running VMs).
---

# gcp-vps-skill

Use the bundled zero-dependency Python 3.10+ controller `.agents/skills/gcp-vps-skill/scripts/gcpvps.py` (wrapping the official `gcloud` CLI) to manage Google Cloud Compute Engine personal VPS instances safely within monthly Google Cloud credit allowances.

## Core Safety Rules (Always Enforce)

1. **Cost-safe defaults on creation**: Always use `--network-tier=STANDARD` (200 GiB/month account-wide free internet egress), `--boot-disk-type=pd-standard` (default 10 GB), and **ephemeral external IPv4** (released when stopped). Never create `PREMIUM` network tier or reserve static external IPs unless the user explicitly asks and acknowledges the cost.
2. **Prevent double-billing on region switches**: Before starting or creating a VM in a new region, stop other running managed VMs first (use `switch-region`, which enforces this automatically).
3. **Always dry-run destructive or billable changes first when unsure**: Pass `--dry-run` to preview the exact `gcloud` commands and estimated monthly cost before executing `create`, `delete`, `switch-region`, or `schedule`.
4. **Never claim GCP Billing Budgets auto-stop VMs**: Standard GCP Billing Budgets only send notifications (email/Pub/Sub) and do **not** stop VMs automatically. Always explain this boundary when discussing budgets.
5. **Instance Schedule IAM prerequisite**: Native Compute Engine Instance Schedules require the Compute Engine Service Agent (`service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com`) to hold `roles/compute.instanceAdmin.v1` (or `compute.instances.start`/`stop`). Without it, policies attach cleanly but silently fail to power VMs on/off. Check and offer `schedule grant-iam`.
6. **Never touch credentials or global OS settings**: Do not export or commit service-account JSON keys, and do not modify unrelated GCP projects or production VMs (all VMs created by this skill are tagged `managed-by=gcp-vps-skill`).

## Standard Agent Workflow

Run commands with `python .agents/skills/gcp-vps-skill/scripts/gcpvps.py <subcommand>` (add `--json` whenever you want structured output to inspect programmatically).

### 1. Environment & Project Check
```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py doctor
```
Verifies `gcloud` binary (including automatic fallback to default Windows/macOS install locations if the shell PATH has not refreshed yet), active login account, default project, billing status, and Compute Engine API (`compute.googleapis.com`). If a project or Compute Engine API is not configured yet, use the built-in onboarding helpers:
```bash
# List projects with billing status so the user can pick the credit-backed project
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py projects --with-billing

# Select active project & enable Compute Engine API
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py set-project <PROJECT_ID>
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py enable-api
```

### 2. Region Presets & Cost Estimation
Before creating a VM, inspect presets and estimate monthly cost against the user's monthly credit tier (e.g., AI Pro $10, AI Ultra 5x $40, AI Ultra 20x $100):
```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py presets
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py estimate \
  --region asia-east1 \
  --machine-type e2-micro \
  --hours-per-day 16 \
  --disk-gb 10 \
  --credit 10
```

### 3. Provision a Cost-Safe VM
Preview first with `--dry-run`, then execute after user confirmation:
```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py create \
  --name vps-tw \
  --region asia-east1 \
  --machine-type e2-micro \
  --disk-gb 10 \
  --dry-run
```
Optional flags:
- `--spot` for Spot VM (`--provisioning-model=SPOT --instance-termination-action=STOP`)
- `--schedule <policy-name>` to attach an existing regional Instance Schedule at creation time
- `--zone <exact-zone>` to override the preset's default zone
- `--image-family debian-12 --image-project debian-cloud` (defaults)

### 4. Daily Lifecycle & Region Switching
```bash
# List VMs with IP, network tier, disk type, Spot status, and attached schedules
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py list

# Start / stop / delete (zone is auto-resolved if VM name is unique)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py start vps-tw
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py stop vps-tw
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py delete vps-tw

# Safe region switch: stops other running managed VMs first, then starts (or creates) target
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py switch-region \
  --target-region asia-northeast1 \
  --create-if-missing
```

### 5. Native Auto Start/Stop Schedules (Instance Schedules)
```bash
# 1) Check/grant required IAM binding to Compute Engine Service Agent
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule grant-iam --dry-run

# 2) Create a regional schedule (e.g. start 08:00, stop 01:00 Beijing time)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule create \
  --name daily-sleep \
  --region asia-east1 \
  --start-cron "0 8 * * *" \
  --stop-cron "0 1 * * *" \
  --timezone "Asia/Shanghai"

# 3) Attach schedule to a VM
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule attach \
  --policy daily-sleep \
  --instance vps-tw
```

### 6. Cost-Leak Audit
Run periodically or whenever the user suspects unexpected spend:
```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py audit
```
Checks for:
- VMs using `PREMIUM` network tier (HIGH severity)
- Unused reserved static external IPv4 addresses (`$0.01/hr` idle fee, HIGH severity)
- Multiple simultaneously `RUNNING` VMs (MEDIUM severity)
- Running VMs without any Instance Schedule attached (MEDIUM severity)
- Non-`pd-standard` disks or unattached orphaned disks (MEDIUM severity)
- Active static external IPv4 addresses (INFO/LOW reminder)

## References

- Read [references/cost-and-regions.md](references/cost-and-regions.md) for full Google One AI credit tiers, region codes, Always Free rules, and itemized GCP pricing.
- Read [references/guardrails-and-budget.md](references/guardrails-and-budget.md) for Billing Budget setup, Pub/Sub + Cloud Run Function hard-cap concepts, 200 GiB egress accounting, and Instance Schedule IAM troubleshooting.
