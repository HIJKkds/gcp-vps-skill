---
name: gcp-vps-skill
description: >-
  Manage personal Google Cloud Compute Engine VPS instances with cost-safe guardrails via a zero-dependency Python controller wrapping the official `gcloud` CLI. Use when the user wants to provision a GCP VPS using monthly Google One / Google Cloud credits, estimate monthly spend, start/stop or switch VM regions safely, attach native Compute Engine Instance Schedules (auto start/stop), or audit a GCP project for billing traps (Premium network tier, unused static IPv4s, non-standard disks, or multiple running VMs).
---

# gcp-vps-skill

Use the bundled zero-dependency Python 3.10+ controller `.agents/skills/gcp-vps-skill/scripts/gcpvps.py` (wrapping the official `gcloud` CLI) to manage Google Cloud Compute Engine personal VPS instances safely within monthly Google Cloud credit allowances.

## Pre-Flight Eligibility Gates (Check Before Every Choke Point)

Before executing any step that may stall, fail, or incur charges, **verify eligibility first and clearly inform the user if a prerequisite is missing**:

1. **Google One Credit & Billing Eligibility**: Before provisioning, confirm with the user that they have claimed their Google One AI Pro ($10/mo) or AI Ultra ($40/$100/mo) developer credits on the **same Google account** and linked them to a GCP project (`projects --with-billing`). If `billingEnabled` is `false`, STOP and direct the user to the Billing console link rather than running `enable-api` or `create`.
2. **Network & `gcloud` CLI Eligibility**: Run `preflight --region <target>` first. The HTTPS proxy probe verifies TLS certificates and hostname before sending proxy credentials; authenticated plaintext HTTP proxies are refused. Keep credentials out of chat and logs. If `gcloud` is missing and the user asks to install it via `winget`, warn upfront that Windows will show a UAC prompt and installation takes ~3–6 minutes.
3. **Compute Engine API & Regional Quota Eligibility**: `preflight --region <target>` verifies both `compute.googleapis.com` and remaining regional `CPUS` / `IN_USE_ADDRESSES` quotas. If a new account has `0` regional IPv4 or CPU quota, report it upfront and suggest another region or checking Billing verification instead of hitting `QUOTA_EXCEEDED`.
4. **Instance Schedule IAM Eligibility**: Before attaching any Instance Schedule, run `preflight --for-schedule` (or preview `schedule grant-iam`). Without `compute.instances.start` and `compute.instances.stop` permissions on `service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com` (via a least-privilege custom role or `roles/compute.instanceAdmin.v1`), schedules attach cleanly but silently fail to power VMs on/off.
5. **Fresh VM SSH Warm-Up**: After `create`, wait ~10–15 seconds before running `bootstrap` or `ssh` so Debian cloud-init / `sshd` finishes first-boot key propagation.
6. **Local Client Eligibility (Ask + Detect First)**: Before ever suggesting downloading Clash Verge Rev, **ask the user** whether they already have a proxy client AND run `client detect` (checks known clients + active loopback proxy ports). When exporting configs, **prefer a complete `.yaml` file for local file import** over raw single-line share URIs (which some clients fail to parse).

## Core Safety Rules (Always Enforce)

1. **Cost-safe & least-privilege defaults on creation**: Always use `--network-tier=STANDARD` (200 GiB/month account-wide free internet egress), `--boot-disk-type=pd-standard` (default 10 GB), **ephemeral external IPv4**, and `--no-service-account --no-scopes` (unless the user explicitly needs cloud API access from inside the VM). Never create `PREMIUM` network tier or reserve static external IPs unless explicitly requested. Note that **Spot/preemptible VMs are generally excluded from Google Cloud developer credit eligibility**; use regular on-demand `e2-micro` for credit-backed usage.
2. **Scope and approval**: Pin the project and verify the exact target. SSH, bootstrap, maintenance, SSH traffic checks, schedule bindings, firewall tagging, and lifecycle actions default to `managed-by=gcp-vps-skill` instances. Only use `--allow-unmanaged`, `--allow-unmanaged-target`, or `--stop-all-running` after the user explicitly approves the exact resources. For `delete`, `schedule delete`, and `firewall close`, always run `--dry-run --json` first, show the user the project, resource ID, and affected resources (including ALL attached boot and data disks and their `autoDelete` flags for VM deletion), then repeat with `--confirm-delete --plan-id PLAN_ID` from that preview. If the resource changes before execution, stop and request approval on a new preview. Retained disks still incur monthly charges. On `switch-region` failures, check the rollback report (especially after timeouts); switching never copies data.
3. **Pricing and preflight**: Creation, including `switch-region --create-if-missing`, runs required preflight checks (network, auth, project, billing, Compute API, regional quotas, and schedule IAM when `--schedule` is set) before any write. Stop on failed or unknown prerequisites. When pricing is unknown, creation pauses by default; only pass `--accept-unknown-price` after the user verifies official pricing and explicitly accepts it. Billing linkage does not verify credit balance.
4. **Never claim GCP Budgets auto-stop VMs or guarantee zero spend**: Standard GCP Billing Budgets only send delayed notifications, and spend caps do not stop existing compute/storage charges.
5. **Least-privilege Instance Schedule IAM**: `schedule grant-iam` defaults to preview-only (and prints a least-privilege custom role option with only `compute.instances.start`/`stop`); it only executes project-level IAM binding when `--apply` is explicitly passed by an admin. Unconditional project custom roles are verified via `includedPermissions`; conditional bindings remain `UNKNOWN`.
6. **Credentials and networks**: Do not put passwords, UUIDs, or tokens in commands or logs. Prefer a blank private config template (`write_private_text` enforces owner-only permissions and rejects symlinks). Update a single named node in a supported block-list profile and stop if the match is ambiguous or duplicated. For `firewall open`, specify explicit `--source-ranges`, target `--network` (defaults to `default`), and a dedicated tag; full internet exposure requires `--allow-public`. If `shared_targets` is non-empty, switch to a dedicated tag or obtain explicit approval before passing `--allow-shared-tag --plan-id PLAN_ID` from the preview. `firewall close` only deletes verified `Managed by gcp-vps-skill` rules.
7. **Ask the user AND detect local clients before prompting any download**: Do NOT rely solely on hardcoded client fingerprints. Before recommending or installing Clash Verge Rev (or any similar open-source client), ALWAYS (a) ask the user whether they already use a proxy/network client AND (b) run `client detect` (checks known clients plus active loopback proxy ports). Prefer exporting a complete `.yaml` file for local file import over raw single-line share URIs. Only run `client install --yes` after explicit user confirmation.

## Standard Agent Workflow

Run commands with `python .agents/skills/gcp-vps-skill/scripts/gcpvps.py <subcommand>` (add `--json` whenever you want structured output to inspect programmatically).

### 1. Pre-Flight Eligibility & Environment Check
```bash
# Recommended full pre-flight gate before provisioning or scheduling
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py preflight --region asia-east1 --for-schedule

# Lightweight environment check
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py doctor
```
Verifies Google API network reachability, `gcloud` binary (with automatic Windows/macOS install-path fallback), active login account, default project, billing linkage, Compute Engine API, regional `CPUS`/`IN_USE_ADDRESSES` quotas, Compute Engine Service Agent IAM binding, and local proxy client status. If a project or Compute Engine API is not configured yet, use the built-in onboarding helpers:
```bash
# List projects with billing status so the user can pick the credit-backed project
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py projects --with-billing

# Select active project & enable Compute Engine API (first-time enable takes ~30-60s)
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
- `--spot` for Spot VM (`--provisioning-model=SPOT --instance-termination-action=STOP`; typically excluded from monthly developer credits)
- `--schedule <policy-name>` to attach an existing regional Instance Schedule at creation time (triggers Service Agent IAM check)
- `--zone <exact-zone>` to override the preset's default zone
- `--image-family debian-12 --image-project debian-cloud` (defaults)
- `--accept-unknown-price` ONLY after the user manually verifies official pricing for an unpriced machine/region
- `--attach-default-sa` ONLY if the user explicitly needs the default Compute Engine service account inside the VM

### 4. Daily Lifecycle & Region Switching
```bash
# List VMs with IP, network tier, disk type, Spot status, and attached schedules
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py list

# Preview deletion with disk retention. Retained disks continue to incur charges.
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py start vps-tw
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py stop vps-tw
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py delete vps-tw --keep-all-disks --dry-run --json
# After user approval, replace PLAN_ID with the matching plan_id from the preview.
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py delete vps-tw --keep-all-disks --confirm-delete --plan-id PLAN_ID

# Safe region switch: stops other running managed VMs first, then starts (or creates) target
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py switch-region \
  --target-region asia-northeast1 \
  --create-if-missing --dry-run
```

### 5. Native Auto Start/Stop Schedules (Instance Schedules)
```bash
# 1) Preview admin IAM commands (includes least-privilege custom role; add --apply only if admin approves)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule grant-iam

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

# 4) Delete a schedule (preview first to obtain plan_id, ensure no VMs are attached)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule delete \
  --name daily-sleep --region asia-east1 --dry-run --json
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule delete \
  --name daily-sleep --region asia-east1 --confirm-delete --plan-id PLAN_ID
```

### 6. Post-Provisioning Setup, Firewall & Ongoing Maintenance
After a VM is created, ask the user which optional modules they want, preview with `--dry-run`, and execute via `gcloud compute ssh`:
```bash
# Modular initialization (--preset basic = BBR + 1024MB Swap + vnstat + unattended-upgrades)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py bootstrap vps-tw --preset basic --dry-run
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py bootstrap vps-tw --bbr --swap 1024 --vnstat --fail2ban --harden-ssh

# Tag-scoped VPC firewall rules (--network defaults to default; --source-ranges required;
# 0.0.0.0/0 requires --allow-public; shared_targets requires --allow-shared-tag --plan-id PLAN_ID)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall list
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall open \
  --name allow-vps-https --ports tcp:443,udp:443 --tag vps-edge \
  --source-ranges 203.0.113.5/32 --instance vps-tw --dry-run --json

# Close a managed firewall rule (preview first to obtain plan_id)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall close \
  --name allow-vps-https --dry-run --json
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall close \
  --name allow-vps-https --confirm-delete --plan-id PLAN_ID

# Routine health check (or add --upgrade for apt upgrade; managed VMs only by default)
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py maintain vps-tw
```

### 7. Traffic & Egress Monitoring (200 GiB Free Quota Guard)
```bash
# Month-to-date egress across the project via Cloud Monitoring API
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic

# Fallback / on-box check via vnstat or /proc/net/dev over SSH
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic --via-ssh --instance vps-tw
```

### 8. Local Open-Source Client Integration (Detect First, Then Sync Ephemeral IP)
```bash
# STEP 1 (MANDATORY before suggesting downloads): detect existing local clients
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client detect

# STEP 2 (ONLY if no client detected and user agrees): preview / install Clash Verge Rev
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client install --client clash-verge-rev --dry-run
# python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client install --client clash-verge-rev --yes

# STEP 3: export a standalone Clash/Mihomo YAML profile file & refresh ephemeral IP after reboot
# Note: Prefer exporting a complete `.yaml` file for local file import over raw single-line
# share URIs (`vless://` / `hysteria2://`), because some clients (e.g. Nodex, Clash Verge)
# occasionally fail to parse complex URI query parameters reliably.
# Direct client-to-VPS connection is recommended for daily use so switching
# (old proxy -> direct ISP -> new VPS) avoids SSH-tunnel reset & TUN self-loops.
# If testing via a local SSH tunnel (127.0.0.1), also pass --instance (or --bypass-ip)
# so a top `IP-CIDR,<VPS_IP>/32,DIRECT,no-resolve` anti-loop rule is injected automatically.
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client export-profile \
  --instance vps-tw --type socks5 --port 1080 --output ~/gcp-vps-tw.yaml
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client update-ip \
  --profile ~/gcp-vps-tw.yaml --instance vps-tw
```

### 9. Cost-Leak Audit
Run periodically or whenever the user suspects unexpected spend:
```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py audit
```
Checks for (read-only report; never mutates resources):
- VMs using `PREMIUM` network tier (HIGH severity)
- Unused reserved static external IPv4 addresses (`$0.01/hr` idle fee, HIGH severity)
- Attached Instance Schedules missing Service Agent start/stop IAM permissions (HIGH severity)
- Multiple simultaneously `RUNNING` VMs (MEDIUM severity)
- Running VMs without any Instance Schedule attached (MEDIUM severity)
- Non-`pd-standard` disks or unattached orphaned disks (MEDIUM severity)
- Active static external IPv4 addresses (INFO/LOW reminder)

## References

- Read [references/cost-and-regions.md](references/cost-and-regions.md) for full Google One AI credit tiers, region codes, Always Free rules, and itemized GCP pricing.
- Read [references/guardrails-and-budget.md](references/guardrails-and-budget.md) for Billing Budget setup, Pub/Sub + Cloud Run Function hard-cap concepts, 200 GiB egress accounting, and Instance Schedule IAM troubleshooting.
- Read [references/maintenance-and-clients.md](references/maintenance-and-clients.md) for post-provisioning bootstrap options, dual-source traffic monitoring, local client detection rules, and ephemeral IP syncing.
- Read [references/troubleshooting-and-prereqs.md](references/troubleshooting-and-prereqs.md) for the complete stage-by-stage eligibility checklist and troubleshooting guide for every common choke point.
