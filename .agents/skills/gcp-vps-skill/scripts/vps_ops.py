"""Post-provisioning setup, maintenance, firewall, SSH, and traffic monitoring helpers
for gcp-vps-skill (zero third-party dependencies, Python 3.10+ stdlib only).
"""

from __future__ import annotations

import base64
import datetime as dt
import json
import re
import shlex
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

GIB_BYTES = 1024 ** 3
STANDARD_FREE_EGRESS_GIB = 200.0
FIREWALL_RULE_RE = re.compile(r"^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$")
PORT_SPEC_RE = re.compile(r"^(tcp|udp):([0-9]{1,5}(-[0-9]{1,5})?)(,[0-9]{1,5}(-[0-9]{1,5})?)*$")


def validate_firewall_rule_name(name: str, error_cls: type[Exception]) -> str:
    if not FIREWALL_RULE_RE.match(name):
        raise error_cls(
            f"非法防火墙规则名 `{name}`：必须以小写字母开头，仅含小写字母/数字/连字符，长度 1-63。"
        )
    return name


def validate_ports_spec(ports: str, error_cls: type[Exception]) -> str:
    parts = [p.strip().lower() for p in ports.split(",") if p.strip()]
    if not parts:
        raise error_cls("--ports 不能为空，例如 `tcp:443` 或 `tcp:443,udp:443`。")
    for part in parts:
        if not PORT_SPEC_RE.match(part):
            raise error_cls(
                f"非法端口规格 `{part}`，请使用 `tcp:<port>` 或 `udp:<port>`（支持范围如 `tcp:8000-8010`）。"
            )
    return ",".join(parts)


def build_bootstrap_script(
    *,
    enable_bbr: bool = False,
    swap_mb: int = 0,
    install_vnstat: bool = False,
    unattended_upgrades: bool = False,
    install_fail2ban: bool = False,
    harden_ssh: bool = False,
) -> str:
    """Generate an idempotent POSIX shell script for Debian/Ubuntu VPS initialization."""
    steps: list[str] = [
        "set -euo pipefail",
        'export PATH="$PATH:/usr/sbin:/sbin"',
        "export DEBIAN_FRONTEND=noninteractive",
        "echo '[gcp-vps-skill] Starting post-provisioning bootstrap...'",
    ]

    apt_pkgs: list[str] = []
    if install_vnstat:
        apt_pkgs.append("vnstat")
    if unattended_upgrades:
        apt_pkgs.append("unattended-upgrades")
    if install_fail2ban:
        apt_pkgs.append("fail2ban")

    if apt_pkgs:
        pkg_str = " ".join(apt_pkgs)
        steps.append(
            f"sudo apt-get update -qq && sudo apt-get install -y -qq {pkg_str}"
        )

    if swap_mb > 0:
        steps.append(
            "if ! swapon --show | grep -q '/swapfile'; then "
            f"sudo fallocate -l {swap_mb}M /swapfile || sudo dd if=/dev/zero of=/swapfile bs=1M count={swap_mb}; "
            "sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile; "
            "grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null; "
            "echo 'vm.swappiness=20' | sudo tee /etc/sysctl.d/99-gcp-vps-swap.conf >/dev/null; "
            "sudo sysctl -p /etc/sysctl.d/99-gcp-vps-swap.conf >/dev/null; "
            "fi"
        )

    if enable_bbr:
        steps.append(
            "printf 'net.core.default_qdisc=fq\\nnet.ipv4.tcp_congestion_control=bbr\\n' "
            "| sudo tee /etc/sysctl.d/99-gcp-vps-bbr.conf >/dev/null && "
            "sudo sysctl --system >/dev/null"
        )

    if install_vnstat:
        steps.append("sudo systemctl enable --now vnstat")

    if unattended_upgrades:
        steps.append(
            "printf 'APT::Periodic::Update-Package-Lists \"1\";\\n"
            "APT::Periodic::Unattended-Upgrade \"1\";\\n' "
            "| sudo tee /etc/apt/apt.conf.d/20auto-upgrades >/dev/null"
        )

    if install_fail2ban:
        steps.append("sudo systemctl enable --now fail2ban")

    if harden_ssh:
        steps.append(
            "printf 'PasswordAuthentication no\\nKbdInteractiveAuthentication no\\n"
            "PermitRootLogin prohibit-password\\n' "
            "| sudo tee /etc/ssh/sshd_config.d/99-gcp-vps-hardening.conf >/dev/null && "
            "sudo sshd -t && (sudo systemctl reload ssh || sudo systemctl reload sshd)"
        )

    steps.append(
        "echo '[gcp-vps-skill] Done. TCP congestion:' $(sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || echo unknown)"
    )
    return "\n".join(steps)


def build_maintain_script(run_upgrade: bool = False) -> str:
    """Build a read-only health/traffic inspection script (plus optional apt upgrade)."""
    lines = [
        "set -euo pipefail",
        'export PATH="$PATH:/usr/sbin:/sbin"',
        "echo '=== HOST ==='",
        "whoami",
        "uname -srm",
        "uptime -p 2>/dev/null || uptime",
        "echo '=== MEMORY ==='",
        "free -h",
        "echo '=== DISK ==='",
        "df -h /",
        "echo '=== NETWORK_BBR ==='",
        "sysctl -n net.ipv4.tcp_congestion_control 2>/dev/null || echo unknown",
        "echo '=== TRAFFIC_VNSTAT ==='",
        "if command -v vnstat >/dev/null 2>&1; then vnstat --oneline b 2>/dev/null || vnstat -m; else echo 'vnstat_not_installed'; fi",
        "echo '=== PROC_NET_DEV ==='",
        "awk 'NR>2 && $1 !~ /^lo:/ {print $1, \"rx_bytes=\"$2, \"tx_bytes=\"$10}' /proc/net/dev",
        "echo '=== APT_UPDATES ==='",
        "apt list --upgradable 2>/dev/null | grep -c '/' || true",
    ]
    if run_upgrade:
        lines.extend(
            [
                "echo '=== UPGRADE ==='",
                "export DEBIAN_FRONTEND=noninteractive",
                "sudo apt-get update -qq && sudo apt-get upgrade -y -qq && sudo apt-get autoremove -y -qq",
            ]
        )
    return "\n".join(lines)


def parse_vnstat_oneline(line: str) -> dict[str, Any] | None:
    """Parse `vnstat --oneline b` semicolon-separated byte output.

    Format (vnStat v2):
    1;iface;day_date;day_rx;day_tx;day_tot;day_rate;month_date;month_rx;month_tx;month_tot;month_rate;all_rx;all_tx;all_tot
    """
    parts = [p.strip() for p in line.strip().split(";")]
    if len(parts) < 15 or parts[0] != "1":
        return None
    try:
        return {
            "interface": parts[1],
            "day": {
                "label": parts[2],
                "rx_gib": round(int(parts[3]) / GIB_BYTES, 3),
                "tx_gib": round(int(parts[4]) / GIB_BYTES, 3),
            },
            "month": {
                "label": parts[7],
                "rx_gib": round(int(parts[8]) / GIB_BYTES, 3),
                "tx_gib": round(int(parts[9]) / GIB_BYTES, 3),
            },
            "all_time": {
                "rx_gib": round(int(parts[12]) / GIB_BYTES, 3),
                "tx_gib": round(int(parts[13]) / GIB_BYTES, 3),
            },
        }
    except ValueError:
        return None


def parse_proc_net_dev(output: str) -> dict[str, dict[str, float]]:
    stats: dict[str, dict[str, float]] = {}
    for line in output.splitlines():
        line = line.strip()
        if not line or "rx_bytes=" not in line:
            continue
        parts = line.split()
        iface = parts[0].rstrip(":")
        kv = dict(p.split("=", 1) for p in parts[1:] if "=" in p)
        try:
            stats[iface] = {
                "rx_gib": round(int(kv.get("rx_bytes", "0")) / GIB_BYTES, 3),
                "tx_gib": round(int(kv.get("tx_bytes", "0")) / GIB_BYTES, 3),
            }
        except ValueError:
            continue
    return stats


def summarize_monitoring_timeseries(
    sent_series: list[dict[str, Any]],
    received_series: list[dict[str, Any]],
    *,
    free_limit_gib: float = STANDARD_FREE_EGRESS_GIB,
) -> dict[str, Any]:
    """Aggregate Cloud Monitoring API timeSeries payloads into per-instance & total GiB."""
    per_instance: dict[str, dict[str, Any]] = {}

    def _accumulate(series_list: list[dict[str, Any]], key: str) -> None:
        for ts in series_list:
            res_labels = (ts.get("resource") or {}).get("labels") or {}
            metric_labels = (ts.get("metric") or {}).get("labels") or {}
            inst_id = res_labels.get("instance_id", "unknown")
            inst_name = metric_labels.get("instance_name") or inst_id
            zone = res_labels.get("zone", "unknown")
            bucket_key = f"{inst_name}@{zone}"
            entry = per_instance.setdefault(
                bucket_key,
                {
                    "instance_name": inst_name,
                    "instance_id": inst_id,
                    "zone": zone,
                    "sent_bytes": 0,
                    "received_bytes": 0,
                },
            )
            for point in ts.get("points") or []:
                val = point.get("value") or {}
                raw_num = val.get("int64Value")
                if raw_num is None:
                    raw_num = val.get("doubleValue", 0)
                try:
                    entry[key] += int(float(raw_num))
                except (TypeError, ValueError):
                    continue

    _accumulate(sent_series, "sent_bytes")
    _accumulate(received_series, "received_bytes")

    instances_out: list[dict[str, Any]] = []
    total_sent_bytes = 0
    total_received_bytes = 0
    for item in per_instance.values():
        total_sent_bytes += item["sent_bytes"]
        total_received_bytes += item["received_bytes"]
        instances_out.append(
            {
                "instance_name": item["instance_name"],
                "instance_id": item["instance_id"],
                "zone": item["zone"],
                "egress_gib": round(item["sent_bytes"] / GIB_BYTES, 3),
                "ingress_gib": round(item["received_bytes"] / GIB_BYTES, 3),
            }
        )

    instances_out.sort(key=lambda x: x["egress_gib"], reverse=True)
    total_egress_gib = round(total_sent_bytes / GIB_BYTES, 3)
    total_ingress_gib = round(total_received_bytes / GIB_BYTES, 3)
    pct = round((total_egress_gib / free_limit_gib) * 100.0, 1) if free_limit_gib > 0 else 0.0

    if pct >= 90.0:
        status = "CRITICAL"
    elif pct >= 70.0:
        status = "WARN"
    else:
        status = "OK"

    return {
        "total_egress_gib": total_egress_gib,
        "total_ingress_gib": total_ingress_gib,
        "standard_free_limit_gib": free_limit_gib,
        "free_quota_used_pct": pct,
        "remaining_free_gib": round(max(0.0, free_limit_gib - total_egress_gib), 3),
        "status": status,
        "instances": instances_out,
        "note": (
            "Cloud Monitoring 指标统计的是 VM 网卡层发送字节数（含内网/管理流量，略高于或近似互联网出站账单口径）；"
            "Standard Tier 200 GiB 免费额度按整个结算账号跨区域汇总，最终计费以 Billing Reports 为准。"
        ),
    }


def query_monitoring_series(
    project: str,
    access_token: str,
    metric_type: str,
    start_iso: str,
    end_iso: str,
    *,
    instance_name: str | None = None,
    http_get: Callable[[str, dict[str, str]], dict[str, Any]] | None = None,
    error_cls: type[Exception] = RuntimeError,
) -> list[dict[str, Any]]:
    filter_parts = [f'metric.type="{metric_type}"']
    if instance_name:
        filter_parts.append(f'metric.labels.instance_name="{instance_name}"')

    params = {
        "filter": " AND ".join(filter_parts),
        "interval.startTime": start_iso,
        "interval.endTime": end_iso,
        "aggregation.alignmentPeriod": "86400s",
        "aggregation.perSeriesAligner": "ALIGN_SUM",
        "view": "FULL",
    }
    base_url = f"https://monitoring.googleapis.com/v3/projects/{urllib.parse.quote(project)}/timeSeries"
    headers = {"Authorization": f"Bearer {access_token}"}

    all_series: list[dict[str, Any]] = []
    page_token: str | None = None

    while True:
        q = dict(params)
        if page_token:
            q["pageToken"] = page_token
        url = f"{base_url}?{urllib.parse.urlencode(q)}"
        if http_get is not None:
            payload = http_get(url, headers)
        else:
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                raise error_cls(
                    f"Cloud Monitoring API 请求失败 (HTTP {exc.code})：{body[:300]}\n"
                    "请确认已启用 monitoring.googleapis.com，或改用 `--via-ssh` 读取机内流量统计。"
                ) from exc
            except urllib.error.URLError as exc:
                raise error_cls(f"无法连接 Cloud Monitoring API：{exc.reason}") from exc

        all_series.extend(payload.get("timeSeries") or [])
        page_token = payload.get("nextPageToken")
        if not page_token:
            break

    return all_series


def compute_time_window(days: int | None = None, now_utc: dt.datetime | None = None) -> tuple[str, str]:
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if days is not None and days > 0:
        start = now - dt.timedelta(days=days)
    else:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return (
        start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )


def encode_remote_script(script: str) -> str:
    """Encode multi-line POSIX shell scripts as single-line Base64 so Windows gcloud.cmd
    never mangles newlines or quotes when forwarding --command."""
    if "\n" not in script and "\r" not in script and '"' not in script:
        return script
    b64 = base64.b64encode(script.encode("utf-8")).decode("ascii")
    return f"echo {b64} | base64 -d | bash"


def format_ssh_command(instance: str, zone: str, remote_command: str | None = None) -> list[str]:
    args = ["compute", "ssh", instance, f"--zone={zone}"]
    if remote_command:
        args.extend(["--command", encode_remote_script(remote_command)])
    return args


def quote_shell_preview(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)
