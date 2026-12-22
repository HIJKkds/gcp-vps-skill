---
name: gcp-vps-skill
description: Manage Google Cloud Compute Engine personal VPS instances with scheduled start/stop, region switching, and monthly credit cost guardrails. (WIP placeholder)
---

# gcp-vps-skill (WIP Placeholder)

> This skill is currently a placeholder and under active development.

## Planned Capabilities

1. Provision and inspect Compute Engine VMs with cost-safe defaults (`Standard` network tier, `pd-standard` boot disk, ephemeral IPv4).
2. Configure scheduled start/stop policies or on-demand start/stop to stay within monthly Google Cloud credit allowances.
3. Manage region selection and clean up idle instances or unused static IPs.
4. Check billing budgets, egress usage against the 200 GiB Standard Tier free allowance, and alert/shutdown safeguards.
