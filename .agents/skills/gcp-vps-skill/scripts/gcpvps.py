#!/usr/bin/env python3
"""Zero-dependency Python controller wrapping the official `gcloud` CLI
to manage personal Google Cloud Compute Engine VPS instances with cost-safe guardrails.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Any, Callable, Sequence

MANAGED_LABEL_KEY = "managed-by"
MANAGED_LABEL_VALUE = "gcp-vps-skill"
HOURS_PER_MONTH = 730.0
EXTERNAL_IPV4_HOURLY_USD = 0.005
UNUSED_STATIC_IP_HOURLY_USD = 0.01
STANDARD_FREE_EGRESS_GIB = 200.0
PREMIUM_FREE_EGRESS_GIB = 1.0
ALWAYS_FREE_DISK_GIB = 30.0

INSTANCE_NAME_RE = re.compile(r"^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$")

DISK_RATES_USD_PER_GIB_MONTH: dict[str, float] = {
    "pd-standard": 0.04,
    "pd-balanced": 0.10,
    "pd-ssd": 0.17,
}


@dataclasses.dataclass(frozen=True)
class RegionPreset:
    region: str
    short_code: str
    label: str
    default_zone: str
    always_free_eligible: bool
    e2_micro_hourly_usd: float
    e2_small_hourly_usd: float
    spot_e2_micro_hourly_usd: float
    spot_e2_small_hourly_usd: float
    notes: str


REGION_PRESETS: dict[str, RegionPreset] = {
    "asia-east1": RegionPreset(
        region="asia-east1",
        short_code="tw",
        label="Taiwan (Changhua)",
        default_zone="asia-east1-b",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.0097,
        e2_small_hourly_usd=0.0194,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0098,
        notes="Low-latency Asia primary",
    ),
    "asia-east2": RegionPreset(
        region="asia-east2",
        short_code="hk",
        label="Hong Kong",
        default_zone="asia-east2-a",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.0105,
        e2_small_hourly_usd=0.0210,
        spot_e2_micro_hourly_usd=0.0054,
        spot_e2_small_hourly_usd=0.0105,
        notes="Lowest latency for South/East China",
    ),
    "asia-northeast1": RegionPreset(
        region="asia-northeast1",
        short_code="jp",
        label="Tokyo, Japan",
        default_zone="asia-northeast1-b",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.0097,
        e2_small_hourly_usd=0.0194,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0098,
        notes="Stable Asia primary",
    ),
    "asia-southeast1": RegionPreset(
        region="asia-southeast1",
        short_code="sg",
        label="Singapore",
        default_zone="asia-southeast1-b",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.0097,
        e2_small_hourly_usd=0.0194,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0098,
        notes="Southeast Asia / backup Asia node",
    ),
    "us-west1": RegionPreset(
        region="us-west1",
        short_code="usw1",
        label="Oregon, USA",
        default_zone="us-west1-b",
        always_free_eligible=True,
        e2_micro_hourly_usd=0.0084,
        e2_small_hourly_usd=0.0168,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0085,
        notes="US Always Free eligible (IPv4 still billed)",
    ),
    "us-central1": RegionPreset(
        region="us-central1",
        short_code="usc1",
        label="Iowa, USA",
        default_zone="us-central1-a",
        always_free_eligible=True,
        e2_micro_hourly_usd=0.0084,
        e2_small_hourly_usd=0.0168,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0085,
        notes="US Always Free eligible (IPv4 still billed)",
    ),
    "us-east1": RegionPreset(
        region="us-east1",
        short_code="use1",
        label="South Carolina, USA",
        default_zone="us-east1-b",
        always_free_eligible=True,
        e2_micro_hourly_usd=0.0084,
        e2_small_hourly_usd=0.0168,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0085,
        notes="US Always Free eligible (IPv4 still billed)",
    ),
}

ALWAYS_FREE_REGIONS = {
    r for r, preset in REGION_PRESETS.items() if preset.always_free_eligible
}


class GcpVpsError(RuntimeError):
    """Domain or CLI error with actionable user message."""


@dataclasses.dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str
    argv: list[str]


ExecFunc = Callable[[list[str]], CommandResult]


def _default_gcloud_candidates() -> list[pathlib.Path]:
    candidates: list[pathlib.Path] = []
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            candidates.append(
                pathlib.Path(local_app)
                / "Google"
                / "Cloud SDK"
                / "google-cloud-sdk"
                / "bin"
                / "gcloud.cmd"
            )
        candidates.extend(
            [
                pathlib.Path(r"C:\Program Files (x86)\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
                pathlib.Path(r"C:\Program Files\Google\Cloud SDK\google-cloud-sdk\bin\gcloud.cmd"),
            ]
        )
    else:
        candidates.extend(
            [
                pathlib.Path("/opt/homebrew/share/google-cloud-sdk/bin/gcloud"),
                pathlib.Path("/usr/local/share/google-cloud-sdk/bin/gcloud"),
                pathlib.Path.home() / "google-cloud-sdk" / "bin" / "gcloud",
            ]
        )
    return candidates


class GcloudRunner:
    """Thin wrapper around the `gcloud` CLI with injectable execution for testing."""

    def __init__(
        self,
        project: str | None = None,
        exec_func: ExecFunc | None = None,
        gcloud_bin: str | None = None,
    ) -> None:
        self.project = project
        self._exec_func = exec_func
        self._gcloud_bin = gcloud_bin

    def find_binary(self) -> str | None:
        if self._gcloud_bin is not None:
            return self._gcloud_bin or None
        found = shutil.which("gcloud")
        if found:
            return found
        for candidate in _default_gcloud_candidates():
            if candidate.is_file():
                return str(candidate)
        return None

    def build_argv(self, args: Sequence[str], include_project: bool = True) -> list[str]:
        binary = self.find_binary()
        if not binary:
            raise GcpVpsError(
                "未找到 `gcloud` CLI。请先安装 Google Cloud CLI 并重新打开终端：\n"
                "  Windows: winget install --id Google.CloudSDK --exact\n"
                "  macOS:   brew install --cask google-cloud-sdk\n"
                "  Docs:    https://cloud.google.com/sdk/docs/install"
            )
        argv = [binary, *args]
        if include_project and self.project and "--project" not in args and not any(
            a.startswith("--project=") for a in args
        ):
            argv.append(f"--project={self.project}")
        return argv

    def run(
        self,
        args: Sequence[str],
        *,
        include_project: bool = True,
        check: bool = True,
    ) -> CommandResult:
        argv = self.build_argv(args, include_project=include_project)
        if self._exec_func is not None:
            result = self._exec_func(argv)
        else:
            env = os.environ.copy()
            env["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
            completed = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                check=False,
            )
            result = CommandResult(
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
                argv=argv,
            )
        if check and result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            if "compute.googleapis.com" in detail and (
                "not enabled" in detail.lower() or "has not been used" in detail.lower()
            ):
                raise GcpVpsError(
                    "当前项目尚未启用 Compute Engine API（compute.googleapis.com）。\n"
                    "请先运行 `python gcpvps.py enable-api`（或在控制台启用 Compute Engine API）后再重试。"
                )
            raise GcpVpsError(
                f"gcloud 命令执行失败 (exit {result.returncode}): {' '.join(argv)}\n{detail}"
            )
        return result

    def run_json(
        self,
        args: Sequence[str],
        *,
        include_project: bool = True,
        check: bool = True,
    ) -> Any:
        full_args = list(args)
        if not any(a == "--format" or a.startswith("--format=") for a in full_args):
            full_args.append("--format=json")
        result = self.run(full_args, include_project=include_project, check=check)
        if result.returncode != 0:
            return None
        text = result.stdout.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise GcpVpsError(f"解析 gcloud JSON 输出失败: {exc}\n原始输出: {text[:400]}") from exc


def extract_tail(url_or_name: str) -> str:
    return url_or_name.rsplit("/", 1)[-1] if url_or_name else ""


def zone_to_region(zone: str) -> str:
    parts = zone.split("-")
    if len(parts) >= 3:
        return "-".join(parts[:2])
    return zone


def validate_instance_name(name: str) -> str:
    if not INSTANCE_NAME_RE.match(name):
        raise GcpVpsError(
            f"非法实例名 `{name}`：必须以小写字母开头，仅含小写字母/数字/连字符，长度 1-63 且不能以连字符结尾。"
        )
    return name


def validate_cron(expr: str) -> str:
    fields = expr.strip().split()
    if len(fields) != 5:
        raise GcpVpsError(
            f"非法 CRON 表达式 `{expr}`：Google Cloud Instance Schedule 需要标准 5 段 CRON（例如 `0 8 * * *`）。"
        )
    return " ".join(fields)


def resolve_zone(region: str, zone: str | None) -> tuple[str, str]:
    if zone:
        derived_region = zone_to_region(zone)
        if region and derived_region != region:
            raise GcpVpsError(
                f"可用区 `{zone}` 属于 `{derived_region}`，与指定地区 `{region}` 不一致。"
            )
        return derived_region, zone
    preset = REGION_PRESETS.get(region)
    if preset:
        return preset.region, preset.default_zone
    return region, f"{region}-a"


def estimate_monthly_cost(
    *,
    region: str = "asia-east1",
    machine_type: str = "e2-micro",
    hours_per_day: float = 16.0,
    disk_gb: int = 10,
    disk_type: str = "pd-standard",
    spot: bool = False,
    network_tier: str = "STANDARD",
    egress_gb: float = 50.0,
    credit_usd: float = 10.0,
    china_egress: bool = True,
) -> dict[str, Any]:
    if not (0.0 <= hours_per_day <= 24.0):
        raise GcpVpsError("--hours-per-day 必须在 0 到 24 之间。")
    if disk_gb < 10:
        raise GcpVpsError("--disk-gb 不能小于 10 GiB（Debian/Ubuntu 最小系统盘要求）。")
    if egress_gb < 0:
        raise GcpVpsError("--egress-gb 不能为负数。")

    tier = network_tier.upper()
    if tier not in {"STANDARD", "PREMIUM"}:
        raise GcpVpsError("--network-tier 仅支持 STANDARD 或 PREMIUM。")
    if disk_type not in DISK_RATES_USD_PER_GIB_MONTH:
        raise GcpVpsError(
            f"不支持的磁盘类型 `{disk_type}`，可选: {', '.join(DISK_RATES_USD_PER_GIB_MONTH)}"
        )

    preset = REGION_PRESETS.get(region)
    if preset is None:
        # Fallback to Asia baseline rates for unlisted regions.
        micro_rate, small_rate = 0.0097, 0.0194
        spot_micro_rate, spot_small_rate = 0.0050, 0.0098
        always_free_region = region in ALWAYS_FREE_REGIONS
    else:
        micro_rate = preset.e2_micro_hourly_usd
        small_rate = preset.e2_small_hourly_usd
        spot_micro_rate = preset.spot_e2_micro_hourly_usd
        spot_small_rate = preset.spot_e2_small_hourly_usd
        always_free_region = preset.always_free_eligible

    if machine_type == "e2-micro":
        hourly_compute = spot_micro_rate if spot else micro_rate
    elif machine_type == "e2-small":
        hourly_compute = spot_small_rate if spot else small_rate
    else:
        raise GcpVpsError("当前估算器内置机型仅支持 `e2-micro` 和 `e2-small`。")

    monthly_hours = round(HOURS_PER_MONTH * (hours_per_day / 24.0), 1)
    always_free_compute = always_free_region and machine_type == "e2-micro" and not spot
    compute_usd = 0.0 if always_free_compute else round(hourly_compute * monthly_hours, 2)

    ipv4_usd = round(EXTERNAL_IPV4_HOURLY_USD * monthly_hours, 2)

    billable_disk_gb = float(disk_gb)
    always_free_disk = always_free_region and disk_type == "pd-standard"
    if always_free_disk:
        billable_disk_gb = max(0.0, disk_gb - ALWAYS_FREE_DISK_GIB)
    disk_usd = round(billable_disk_gb * DISK_RATES_USD_PER_GIB_MONTH[disk_type], 2)

    warnings: list[str] = []
    if tier == "STANDARD":
        over_gb = max(0.0, egress_gb - STANDARD_FREE_EGRESS_GIB)
        egress_rate = 0.23 if china_egress else 0.085
        egress_usd = round(over_gb * egress_rate, 2)
        if over_gb > 0:
            warnings.append(
                f"预计出站 {egress_gb:.0f} GiB 超过 Standard Tier 每账号每月 200 GiB 免费额度，超额部分将按高阶梯计费。"
            )
    else:
        over_gb = max(0.0, egress_gb - PREMIUM_FREE_EGRESS_GIB)
        egress_rate = 0.23 if china_egress else 0.12
        egress_usd = round(over_gb * egress_rate, 2)
        warnings.append(
            "选择了 PREMIUM 网络层级：仅含 1 GiB 免费额度，发往中国大陆约 0.23 USD/GiB，极易耗尽赠金。"
        )

    if disk_type != "pd-standard":
        warnings.append(f"磁盘类型为 {disk_type}，建议改用 pd-standard 以压低固定存储开支。")
    if always_free_region and machine_type == "e2-micro" and not spot:
        warnings.append("美区 Always Free 免 1 台 e2-micro 算力与 30 GiB 标准盘，但外部 IPv4 仍按 0.005 USD/小时计费。")

    total_usd = round(compute_usd + ipv4_usd + disk_usd + egress_usd, 2)
    remaining_usd = round(credit_usd - total_usd, 2)

    return {
        "region": region,
        "machine_type": machine_type,
        "spot": spot,
        "hours_per_day": hours_per_day,
        "monthly_hours": monthly_hours,
        "disk_gb": disk_gb,
        "disk_type": disk_type,
        "network_tier": tier,
        "egress_gb": egress_gb,
        "always_free_compute_applied": always_free_compute,
        "always_free_disk_applied": always_free_disk,
        "breakdown_usd": {
            "compute": compute_usd,
            "external_ipv4": ipv4_usd,
            "disk": disk_usd,
            "egress": egress_usd,
        },
        "total_usd": total_usd,
        "credit_usd": credit_usd,
        "remaining_credit_usd": remaining_usd,
        "within_credit": total_usd <= credit_usd,
        "warnings": warnings,
    }


def normalize_instance(raw: dict[str, Any]) -> dict[str, Any]:
    zone = extract_tail(raw.get("zone", ""))
    region = zone_to_region(zone)
    machine_type = extract_tail(raw.get("machineType", ""))
    scheduling = raw.get("scheduling") or {}
    provisioning_model = scheduling.get("provisioningModel") or (
        "PREEMPTIBLE" if scheduling.get("preemptible") else "STANDARD"
    )

    external_ip: str | None = None
    network_tier = "UNKNOWN"
    for nic in raw.get("networkInterfaces") or []:
        for cfg in nic.get("accessConfigs") or []:
            if cfg.get("natIP"):
                external_ip = cfg["natIP"]
            if cfg.get("networkTier"):
                network_tier = cfg["networkTier"]

    boot_disk_gb: int | None = None
    boot_disk_name: str | None = None
    for disk in raw.get("disks") or []:
        if disk.get("boot"):
            size_raw = disk.get("diskSizeGb")
            boot_disk_gb = int(size_raw) if size_raw is not None else None
            boot_disk_name = extract_tail(disk.get("source", ""))
            break

    labels = raw.get("labels") or {}
    policies = [extract_tail(p) for p in (raw.get("resourcePolicies") or [])]

    return {
        "name": raw.get("name", ""),
        "zone": zone,
        "region": region,
        "status": raw.get("status", "UNKNOWN"),
        "machine_type": machine_type,
        "provisioning_model": provisioning_model,
        "external_ip": external_ip,
        "network_tier": network_tier,
        "boot_disk_gb": boot_disk_gb,
        "boot_disk_name": boot_disk_name,
        "schedules": policies,
        "managed": labels.get(MANAGED_LABEL_KEY) == MANAGED_LABEL_VALUE,
    }


def analyze_audit(
    instances: list[dict[str, Any]],
    disks: list[dict[str, Any]],
    addresses: list[dict[str, Any]],
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    norm_instances = [normalize_instance(i) for i in instances]

    running_instances = [i for i in norm_instances if i["status"] == "RUNNING"]
    for inst in norm_instances:
        if inst["network_tier"] == "PREMIUM":
            findings.append(
                {
                    "severity": "HIGH",
                    "code": "PREMIUM_NETWORK_TIER",
                    "resource": f"{inst['name']} ({inst['zone']})",
                    "message": "实例外部网卡使用 PREMIUM 高级网络（发往中国大陆约 0.23 USD/GiB，无 200 GiB 免费出站额度）。建议切换或重建为 STANDARD 标准级。",
                }
            )
        if inst["status"] == "RUNNING" and not inst["schedules"]:
            findings.append(
                {
                    "severity": "MEDIUM",
                    "code": "NO_INSTANCE_SCHEDULE",
                    "resource": f"{inst['name']} ({inst['zone']})",
                    "message": "运行中的实例未绑定定时开关机策略（Instance Schedule），24 小时常开可能略超 10 USD/月赠金。",
                }
            )

    if len(running_instances) > 1:
        names = ", ".join(f"{i['name']}({i['region']})" for i in running_instances)
        findings.append(
            {
                "severity": "MEDIUM",
                "code": "MULTIPLE_RUNNING_VMS",
                "resource": names,
                "message": f"当前同时有 {len(running_instances)} 台实例处于 RUNNING 状态，会叠加消耗算力与 IPv4 赠金。",
            }
        )

    for disk in disks:
        d_name = disk.get("name", "")
        d_zone = extract_tail(disk.get("zone", ""))
        d_type = extract_tail(disk.get("type", ""))
        d_size = disk.get("sizeGb", "?")
        users = disk.get("users") or []
        if d_type and d_type != "pd-standard":
            findings.append(
                {
                    "severity": "MEDIUM",
                    "code": "NON_STANDARD_DISK",
                    "resource": f"{d_name} ({d_zone})",
                    "message": f"磁盘类型为 `{d_type}`（{d_size} GiB），高于 `pd-standard`（0.04 USD/GiB·月）且不享受 Always Free 磁盘额度。",
                }
            )
        if not users:
            findings.append(
                {
                    "severity": "MEDIUM",
                    "code": "ORPHANED_DISK",
                    "resource": f"{d_name} ({d_zone})",
                    "message": f"未挂载到任何实例的孤立磁盘（{d_size} GiB {d_type}），仍会按月持续扣费。",
                }
            )

    for addr in addresses:
        if addr.get("addressType", "EXTERNAL") != "EXTERNAL":
            continue
        a_name = addr.get("name", "")
        a_region = extract_tail(addr.get("region", "")) or "global"
        a_status = addr.get("status", "")
        a_ip = addr.get("address", "")
        if a_status == "RESERVED":
            findings.append(
                {
                    "severity": "HIGH",
                    "code": "UNUSED_STATIC_IP",
                    "resource": f"{a_name} ({a_region}, {a_ip})",
                    "message": "检测到闲置的保留静态外部 IPv4！未挂载实例时收费约 0.01 USD/小时（~7.30 USD/月），比开机还贵一倍，建议立即释放。",
                }
            )
        elif a_status == "IN_USE":
            findings.append(
                {
                    "severity": "LOW",
                    "code": "STATIC_IP_IN_USE",
                    "resource": f"{a_name} ({a_region}, {a_ip})",
                    "message": "实例绑定了静态外部 IPv4；一旦实例关机，该静态 IP 将按闲置价（0.01 USD/小时）计费。建议改用临时 IP。",
                }
            )

    findings.append(
        {
            "severity": "INFO",
            "code": "BUDGET_REMINDER",
            "resource": "billing-budget",
            "message": "提醒：GCP 预算告警（Budgets & alerts）默认只发邮件通知，不会自动停机；200 GiB Standard 免费出站为全账号跨区域共享。",
        }
    )

    severity_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "INFO": 3}
    findings.sort(key=lambda item: severity_rank.get(item["severity"], 9))

    return {
        "summary": {
            "total_instances": len(norm_instances),
            "running_instances": len(running_instances),
            "total_disks": len(disks),
            "external_static_ips": sum(
                1 for a in addresses if a.get("addressType", "EXTERNAL") == "EXTERNAL"
            ),
            "high_count": sum(1 for f in findings if f["severity"] == "HIGH"),
            "medium_count": sum(1 for f in findings if f["severity"] == "MEDIUM"),
        },
        "findings": findings,
    }


def resolve_instance_zone(runner: GcloudRunner, name: str, zone: str | None) -> str:
    if zone:
        return zone
    raw_list = runner.run_json(["compute", "instances", "list"]) or []
    matches = [normalize_instance(i) for i in raw_list if i.get("name") == name]
    if not matches:
        raise GcpVpsError(f"未在当前项目中找到名为 `{name}` 的实例。")
    if len(matches) > 1:
        zones = ", ".join(m["zone"] for m in matches)
        raise GcpVpsError(f"存在多个同名实例 `{name}`（位于 {zones}），请显式传入 `--zone`。")
    return matches[0]["zone"]


def cmd_doctor(runner: GcloudRunner, _args: argparse.Namespace) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    binary = runner.find_binary()
    if not binary:
        checks.append(
            {
                "name": "gcloud_cli",
                "status": "FAIL",
                "detail": "未在 PATH 中找到 gcloud CLI",
                "fix": "Windows: winget install --id Google.CloudSDK --exact | macOS: brew install --cask google-cloud-sdk",
            }
        )
        return {"ok": False, "checks": checks}

    checks.append({"name": "gcloud_cli", "status": "OK", "detail": binary})

    accounts = runner.run_json(
        ["auth", "list", "--filter=status:ACTIVE"],
        include_project=False,
        check=False,
    )
    if accounts:
        acct = accounts[0].get("account", "unknown")
        checks.append({"name": "gcloud_auth", "status": "OK", "detail": acct})
    else:
        checks.append(
            {
                "name": "gcloud_auth",
                "status": "FAIL",
                "detail": "未检测到已登录的 gcloud 账号",
                "fix": "gcloud auth login",
            }
        )

    project = runner.project
    if not project:
        res = runner.run(["config", "get-value", "project"], include_project=False, check=False)
        val = res.stdout.strip()
        if val and val != "(unset)":
            project = val

    if project:
        runner.project = project
        checks.append({"name": "active_project", "status": "OK", "detail": project})
    else:
        checks.append(
            {
                "name": "active_project",
                "status": "FAIL",
                "detail": "未设置默认 GCP 项目",
                "fix": "先运行 `python gcpvps.py projects` 查看项目，再运行 `python gcpvps.py set-project <PROJECT_ID>`",
            }
        )
        return {"ok": False, "checks": checks}

    billing = runner.run_json(
        ["billing", "projects", "describe", project],
        include_project=False,
        check=False,
    )
    if isinstance(billing, dict):
        enabled = bool(billing.get("billingEnabled"))
        checks.append(
            {
                "name": "billing_enabled",
                "status": "OK" if enabled else "FAIL",
                "detail": billing.get("billingAccountName", "未绑定结算账号")
                if enabled
                else "当前项目未启用结算",
                "fix": None if enabled else "在 Google Cloud Console -> Billing 为项目绑定含赠金的结算账号",
            }
        )
    else:
        checks.append(
            {
                "name": "billing_enabled",
                "status": "WARN",
                "detail": "无法通过 CLI 查询结算状态（可能缺少 billing.resourceAssociations.list 权限，属正常现象）",
            }
        )

    services = runner.run_json(
        ["services", "list", "--enabled", "--filter=config.name:compute.googleapis.com"],
        check=False,
    )
    if services:
        checks.append(
            {"name": "compute_api", "status": "OK", "detail": "compute.googleapis.com 已启用"}
        )
    else:
        checks.append(
            {
                "name": "compute_api",
                "status": "FAIL",
                "detail": "Compute Engine API 未启用",
                "fix": "运行 `python gcpvps.py enable-api`（或 `gcloud services enable compute.googleapis.com`）",
            }
        )

    ok = all(c["status"] != "FAIL" for c in checks)
    return {"ok": ok, "project": project, "checks": checks}


def cmd_projects(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    raw_projects = runner.run_json(["projects", "list"], include_project=False) or []
    items: list[dict[str, Any]] = []
    for p in raw_projects:
        pid = p.get("projectId", "")
        entry: dict[str, Any] = {
            "project_id": pid,
            "name": p.get("name", ""),
            "project_number": str(p.get("projectNumber", "")),
            "billing_enabled": None,
            "billing_account": None,
        }
        if args.with_billing and pid:
            b = runner.run_json(
                ["billing", "projects", "describe", pid],
                include_project=False,
                check=False,
            )
            if isinstance(b, dict):
                entry["billing_enabled"] = bool(b.get("billingEnabled"))
                entry["billing_account"] = b.get("billingAccountName") or None
        items.append(entry)
    return {"projects": items}


def cmd_set_project(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    gcloud_args = ["config", "set", "project", args.project_id]
    if args.dry_run:
        return {"dry_run": True, "project_id": args.project_id, "command": ["gcloud", *gcloud_args]}
    runner.run(gcloud_args, include_project=False)
    return {"dry_run": False, "project_id": args.project_id, "configured": True}


def cmd_enable_api(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    gcloud_args = ["services", "enable", "compute.googleapis.com"]
    if args.dry_run:
        return {"dry_run": True, "service": "compute.googleapis.com", "command": ["gcloud", *gcloud_args]}
    runner.run(gcloud_args)
    return {"dry_run": False, "service": "compute.googleapis.com", "enabled": True}


def cmd_presets(_runner: GcloudRunner, _args: argparse.Namespace) -> dict[str, Any]:
    return {
        "presets": [dataclasses.asdict(p) for p in REGION_PRESETS.values()],
        "credit_tiers_usd": {
            "Google AI Pro": 10,
            "Google AI Ultra (5x)": 40,
            "Google AI Ultra (20x)": 100,
        },
    }


def cmd_estimate(_runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    return estimate_monthly_cost(
        region=args.region,
        machine_type=args.machine_type,
        hours_per_day=args.hours_per_day,
        disk_gb=args.disk_gb,
        disk_type=args.disk_type,
        spot=args.spot,
        network_tier=args.network_tier,
        egress_gb=args.egress_gb,
        credit_usd=args.credit,
        china_egress=not args.non_china_egress,
    )


def build_create_args(
    *,
    name: str,
    region: str,
    zone: str | None,
    machine_type: str,
    disk_gb: int,
    disk_type: str,
    network_tier: str,
    image_family: str,
    image_project: str,
    spot: bool,
    schedule: str | None,
    tags: str | None,
    allow_premium: bool,
    allow_non_standard_disk: bool,
) -> tuple[list[str], str, str]:
    validate_instance_name(name)
    resolved_region, resolved_zone = resolve_zone(region, zone)
    tier = network_tier.upper()
    if tier != "STANDARD" and not allow_premium:
        raise GcpVpsError(
            "安全护栏已拦截：默认禁止使用非 STANDARD 网络层级（Premium 发往国内约 0.23 USD/GiB）。"
            "如确需使用，请显式追加 `--allow-premium`。"
        )
    if disk_type != "pd-standard" and not allow_non_standard_disk:
        raise GcpVpsError(
            f"安全护栏已拦截：默认仅允许 `pd-standard` 标准磁盘，当前指定为 `{disk_type}`。"
            "如确需使用，请显式追加 `--allow-non-standard-disk`。"
        )
    if disk_gb < 10:
        raise GcpVpsError("--disk-gb 不能小于 10 GiB。")

    gcloud_args = [
        "compute",
        "instances",
        "create",
        name,
        f"--zone={resolved_zone}",
        f"--machine-type={machine_type}",
        f"--network-tier={tier}",
        f"--boot-disk-type={disk_type}",
        f"--boot-disk-size={disk_gb}GB",
        f"--image-family={image_family}",
        f"--image-project={image_project}",
        f"--labels={MANAGED_LABEL_KEY}={MANAGED_LABEL_VALUE}",
        "--format=json",
    ]
    if spot:
        gcloud_args.extend(
            ["--provisioning-model=SPOT", "--instance-termination-action=STOP"]
        )
    if schedule:
        gcloud_args.append(f"--resource-policies={schedule}")
    if tags:
        gcloud_args.append(f"--tags={tags}")
    return gcloud_args, resolved_region, resolved_zone


def cmd_create(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    gcloud_args, resolved_region, resolved_zone = build_create_args(
        name=args.name,
        region=args.region,
        zone=args.zone,
        machine_type=args.machine_type,
        disk_gb=args.disk_gb,
        disk_type=args.disk_type,
        network_tier=args.network_tier,
        image_family=args.image_family,
        image_project=args.image_project,
        spot=args.spot,
        schedule=args.schedule,
        tags=args.tags,
        allow_premium=args.allow_premium,
        allow_non_standard_disk=args.allow_non_standard_disk,
    )

    est_16h = estimate_monthly_cost(
        region=resolved_region,
        machine_type=args.machine_type if args.machine_type in {"e2-micro", "e2-small"} else "e2-micro",
        hours_per_day=16.0,
        disk_gb=args.disk_gb,
        disk_type=args.disk_type if args.disk_type in DISK_RATES_USD_PER_GIB_MONTH else "pd-standard",
        spot=args.spot,
        network_tier=args.network_tier,
    )
    est_24h = estimate_monthly_cost(
        region=resolved_region,
        machine_type=args.machine_type if args.machine_type in {"e2-micro", "e2-small"} else "e2-micro",
        hours_per_day=24.0,
        disk_gb=args.disk_gb,
        disk_type=args.disk_type if args.disk_type in DISK_RATES_USD_PER_GIB_MONTH else "pd-standard",
        spot=args.spot,
        network_tier=args.network_tier,
    )

    if args.dry_run:
        return {
            "dry_run": True,
            "region": resolved_region,
            "zone": resolved_zone,
            "command": ["gcloud", *gcloud_args],
            "estimated_monthly_usd": {
                "16h_per_day": est_16h["total_usd"],
                "24h_per_day": est_24h["total_usd"],
            },
        }

    created = runner.run_json(gcloud_args)
    inst = normalize_instance(created[0]) if isinstance(created, list) and created else {}
    return {
        "dry_run": False,
        "instance": inst,
        "estimated_monthly_usd": {
            "16h_per_day": est_16h["total_usd"],
            "24h_per_day": est_24h["total_usd"],
        },
    }


def cmd_list(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    raw_list = runner.run_json(["compute", "instances", "list"]) or []
    items = [normalize_instance(i) for i in raw_list]
    if args.managed_only:
        items = [i for i in items if i["managed"]]
    return {"instances": items}


def cmd_lifecycle(
    runner: GcloudRunner, args: argparse.Namespace, action: str
) -> dict[str, Any]:
    zone = resolve_instance_zone(runner, args.instance, args.zone)
    gcloud_args = ["compute", "instances", action, args.instance, f"--zone={zone}"]
    if action == "delete":
        gcloud_args.append("--quiet")

    if args.dry_run:
        return {
            "dry_run": True,
            "action": action,
            "instance": args.instance,
            "zone": zone,
            "command": ["gcloud", *gcloud_args],
        }

    runner.run(gcloud_args)
    info: dict[str, Any] = {
        "dry_run": False,
        "action": action,
        "instance": args.instance,
        "zone": zone,
    }
    if action == "start":
        described = runner.run_json(
            ["compute", "instances", "describe", args.instance, f"--zone={zone}"],
            check=False,
        )
        if isinstance(described, dict):
            info["instance_info"] = normalize_instance(described)
    return info


def cmd_switch_region(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    target_region, target_zone = resolve_zone(args.target_region, args.target_zone)
    raw_list = runner.run_json(["compute", "instances", "list"]) or []
    instances = [normalize_instance(i) for i in raw_list]

    target_inst: dict[str, Any] | None = None
    if args.target_name:
        for inst in instances:
            if inst["name"] == args.target_name and inst["region"] == target_region:
                target_inst = inst
                break
    else:
        for inst in instances:
            if inst["region"] == target_region and inst["managed"]:
                target_inst = inst
                break
        if target_inst is None:
            for inst in instances:
                if inst["region"] == target_region:
                    target_inst = inst
                    break

    to_stop = [
        inst
        for inst in instances
        if inst["status"] == "RUNNING"
        and (args.stop_all_running or inst["managed"])
        and (target_inst is None or inst["name"] != target_inst["name"] or inst["zone"] != target_inst["zone"])
    ]

    planned_commands: list[list[str]] = []
    for inst in to_stop:
        planned_commands.append(
            ["gcloud", "compute", "instances", "stop", inst["name"], f"--zone={inst['zone']}"]
        )

    target_action = "noop"
    create_gcloud_args: list[str] | None = None
    target_name = target_inst["name"] if target_inst else (
        args.target_name
        or f"vps-{REGION_PRESETS[target_region].short_code if target_region in REGION_PRESETS else target_region}"
    )

    if target_inst is not None:
        if target_inst["status"] != "RUNNING":
            target_action = "start"
            planned_commands.append(
                [
                    "gcloud",
                    "compute",
                    "instances",
                    "start",
                    target_inst["name"],
                    f"--zone={target_inst['zone']}",
                ]
            )
    elif args.create_if_missing:
        target_action = "create"
        create_gcloud_args, _, target_zone = build_create_args(
            name=target_name,
            region=target_region,
            zone=target_zone,
            machine_type=args.machine_type,
            disk_gb=args.disk_gb,
            disk_type="pd-standard",
            network_tier="STANDARD",
            image_family=args.image_family,
            image_project=args.image_project,
            spot=args.spot,
            schedule=args.schedule,
            tags=None,
            allow_premium=False,
            allow_non_standard_disk=False,
        )
        planned_commands.append(["gcloud", *create_gcloud_args])
    else:
        raise GcpVpsError(
            f"目标地区 `{target_region}` 中没有现有实例。若需自动按安全默认参数新建，请添加 `--create-if-missing`。"
        )

    if args.dry_run:
        return {
            "dry_run": True,
            "target_region": target_region,
            "target_zone": target_inst["zone"] if target_inst else target_zone,
            "stopping": [f"{i['name']} ({i['zone']})" for i in to_stop],
            "target_action": target_action,
            "target_name": target_name,
            "commands": planned_commands,
        }

    stopped: list[str] = []
    for inst in to_stop:
        runner.run(["compute", "instances", "stop", inst["name"], f"--zone={inst['zone']}"])
        stopped.append(f"{inst['name']} ({inst['zone']})")

    active_inst: dict[str, Any] = {}
    if target_action == "start" and target_inst is not None:
        runner.run(
            ["compute", "instances", "start", target_inst["name"], f"--zone={target_inst['zone']}"]
        )
        described = runner.run_json(
            ["compute", "instances", "describe", target_inst["name"], f"--zone={target_inst['zone']}"],
            check=False,
        )
        active_inst = normalize_instance(described) if isinstance(described, dict) else target_inst
    elif target_action == "create" and create_gcloud_args is not None:
        created = runner.run_json(create_gcloud_args)
        active_inst = normalize_instance(created[0]) if isinstance(created, list) and created else {}
    elif target_inst is not None:
        active_inst = target_inst

    return {
        "dry_run": False,
        "stopped": stopped,
        "target_action": target_action,
        "active_instance": active_inst,
    }


def cmd_schedule_list(runner: GcloudRunner, _args: argparse.Namespace) -> dict[str, Any]:
    raw = runner.run_json(["compute", "resource-policies", "list"]) or []
    schedules = []
    for p in raw:
        isp = p.get("instanceSchedulePolicy")
        if not isp:
            continue
        schedules.append(
            {
                "name": p.get("name", ""),
                "region": extract_tail(p.get("region", "")),
                "start_cron": (isp.get("vmStartSchedule") or {}).get("schedule"),
                "stop_cron": (isp.get("vmStopSchedule") or {}).get("schedule"),
                "timezone": isp.get("timeZone"),
                "status": p.get("status", ""),
            }
        )
    return {"schedules": schedules}


def cmd_schedule_create(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    validate_instance_name(args.name)
    if not args.start_cron and not args.stop_cron:
        raise GcpVpsError("至少需要提供 `--start-cron` 或 `--stop-cron` 中的一个。")

    gcloud_args = [
        "compute",
        "resource-policies",
        "create",
        "instance-schedule",
        args.name,
        f"--region={args.region}",
        f"--timezone={args.timezone}",
    ]
    if args.start_cron:
        gcloud_args.append(f"--vm-start-schedule={validate_cron(args.start_cron)}")
    if args.stop_cron:
        gcloud_args.append(f"--vm-stop-schedule={validate_cron(args.stop_cron)}")
    if args.description:
        gcloud_args.append(f"--description={args.description}")

    if args.dry_run:
        return {
            "dry_run": True,
            "command": ["gcloud", *gcloud_args],
            "iam_note": "请确保已运行 `schedule grant-iam` 给 Compute Engine Service Agent 授予启停权限。",
        }

    runner.run(gcloud_args)
    return {
        "dry_run": False,
        "created": args.name,
        "region": args.region,
        "timezone": args.timezone,
        "start_cron": args.start_cron,
        "stop_cron": args.stop_cron,
        "iam_note": "策略已创建。若首次配置定时开关机，请运行 `schedule grant-iam` 确保 Service Agent 具备启停权限。",
    }


def cmd_schedule_bind(
    runner: GcloudRunner, args: argparse.Namespace, attach: bool
) -> dict[str, Any]:
    zone = resolve_instance_zone(runner, args.instance, args.zone)
    sub = "add-resource-policies" if attach else "remove-resource-policies"
    gcloud_args = [
        "compute",
        "instances",
        sub,
        args.instance,
        f"--zone={zone}",
        f"--resource-policies={args.policy}",
    ]
    if args.dry_run:
        return {"dry_run": True, "command": ["gcloud", *gcloud_args]}
    runner.run(gcloud_args)
    return {
        "dry_run": False,
        "action": "attach" if attach else "detach",
        "policy": args.policy,
        "instance": args.instance,
        "zone": zone,
    }


def cmd_schedule_delete(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    gcloud_args = [
        "compute",
        "resource-policies",
        "delete",
        args.name,
        f"--region={args.region}",
        "--quiet",
    ]
    if args.dry_run:
        return {"dry_run": True, "command": ["gcloud", *gcloud_args]}
    runner.run(gcloud_args)
    return {"dry_run": False, "deleted": args.name, "region": args.region}


def cmd_schedule_grant_iam(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    project = runner.project
    if not project:
        res = runner.run(["config", "get-value", "project"], include_project=False)
        project = res.stdout.strip()
        if not project or project == "(unset)":
            raise GcpVpsError("未设置当前 GCP 项目，请先执行 `gcloud config set project <PROJECT_ID>` 或传入 `--project`。")
        runner.project = project

    proj_info = runner.run_json(["projects", "describe", project], include_project=False)
    if not isinstance(proj_info, dict) or not proj_info.get("projectNumber"):
        raise GcpVpsError(f"无法读取项目 `{project}` 的 projectNumber。")

    project_number = str(proj_info["projectNumber"])
    member = f"serviceAccount:service-{project_number}@compute-system.iam.gserviceaccount.com"
    role = "roles/compute.instanceAdmin.v1"
    gcloud_args = [
        "projects",
        "add-iam-policy-binding",
        project,
        f"--member={member}",
        f"--role={role}",
    ]
    if args.dry_run:
        return {
            "dry_run": True,
            "project": project,
            "project_number": project_number,
            "member": member,
            "role": role,
            "command": ["gcloud", *gcloud_args],
        }
    runner.run(gcloud_args, include_project=False)
    return {
        "dry_run": False,
        "project": project,
        "project_number": project_number,
        "member": member,
        "role": role,
        "granted": True,
    }


def cmd_audit(runner: GcloudRunner, _args: argparse.Namespace) -> dict[str, Any]:
    instances = runner.run_json(["compute", "instances", "list"]) or []
    disks = runner.run_json(["compute", "disks", "list"]) or []
    addresses = runner.run_json(["compute", "addresses", "list"]) or []
    return analyze_audit(instances, disks, addresses)


def print_human(command: str, data: dict[str, Any]) -> None:
    if command == "doctor":
        print(f"Doctor 状态: {'PASS' if data['ok'] else 'NEEDS_ACTION'}")
        for c in data["checks"]:
            print(f"  [{c['status']}] {c['name']}: {c['detail']}")
            if c.get("fix"):
                print(f"        -> 修复建议: {c['fix']}")
        return

    if command == "projects":
        projects = data["projects"]
        if not projects:
            print("未找到可用的 GCP 项目。")
            return
        print("当前账号下的 GCP 项目:")
        for p in projects:
            if p["billing_enabled"] is True:
                b_str = f"已绑结算 ({p['billing_account']})"
            elif p["billing_enabled"] is False:
                b_str = "未绑结算"
            else:
                b_str = "未查询结算(加 --with-billing 可查)"
            print(f"  - {p['project_id']:<30} | {p['name']:<16} | #{p['project_number']} | {b_str}")
        return

    if command == "presets":
        print("推荐地区预设:")
        for p in data["presets"]:
            af = "AlwaysFree" if p["always_free_eligible"] else "Paid/Credit"
            print(
                f"  - {p['region']:<16} ({p['default_zone']:<18}) [{af:<11}] "
                f"e2-micro ~${p['e2_micro_hourly_usd']:.4f}/h | {p['label']} - {p['notes']}"
            )
        return

    if command == "estimate":
        b = data["breakdown_usd"]
        status = "在赠金内" if data["within_credit"] else "超出赠金"
        print(
            f"月成本估算 ({data['region']} | {data['machine_type']}"
            f"{' SPOT' if data['spot'] else ''} | {data['hours_per_day']}h/天 ≈ {data['monthly_hours']}h/月 | "
            f"{data['disk_gb']}GiB {data['disk_type']} | {data['network_tier']}):"
        )
        print(
            f"  算力: ${b['compute']:.2f} | 外部IPv4: ${b['external_ipv4']:.2f} | "
            f"硬盘: ${b['disk']:.2f} | 流量({data['egress_gb']}GiB): ${b['egress']:.2f}"
        )
        print(
            f"  合计: ${data['total_usd']:.2f}/月 | 赠金: ${data['credit_usd']:.2f} | "
            f"结余: ${data['remaining_credit_usd']:.2f} [{status}]"
        )
        for w in data["warnings"]:
            print(f"  [!] {w}")
        return

    if command == "list":
        instances = data["instances"]
        if not instances:
            print("当前项目没有 Compute Engine 实例。")
            return
        for i in instances:
            tag = "[managed]" if i["managed"] else "[unmanaged]"
            sched = ",".join(i["schedules"]) if i["schedules"] else "none"
            print(
                f"  - {i['name']} {tag} | {i['zone']} | {i['status']} | {i['machine_type']}({i['provisioning_model']}) | "
                f"IP={i['external_ip'] or '-'} | Net={i['network_tier']} | Disk={i['boot_disk_gb']}GiB | Schedule={sched}"
            )
        return

    if command == "audit":
        s = data["summary"]
        print(
            f"项目巡检完成: 实例 {s['total_instances']} 台 (运行中 {s['running_instances']}) | "
            f"磁盘 {s['total_disks']} 块 | 静态外部IP {s['external_static_ips']} 个 | "
            f"高危 {s['high_count']} / 中危 {s['medium_count']}"
        )
        for f in data["findings"]:
            print(f"  [{f['severity']}] {f['code']} ({f['resource']}): {f['message']}")
        return

    print(json.dumps(data, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--project",
        default=argparse.SUPPRESS,
        help="Override active gcloud project ID",
    )
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Output structured JSON",
    )

    parser = argparse.ArgumentParser(
        prog="gcpvps.py",
        description="Google Cloud Compute Engine personal VPS manager with cost-safe guardrails.",
    )
    parser.add_argument("--project", default=None, help="Override active gcloud project ID")
    parser.add_argument("--json", action="store_true", default=False, help="Output structured JSON")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "doctor",
        parents=[common],
        help="Check gcloud CLI, login, project, billing, and Compute API",
    )
    p_proj = subparsers.add_parser(
        "projects",
        parents=[common],
        help="List GCP projects for the active account (optionally with billing status)",
    )
    p_proj.add_argument(
        "--with-billing",
        action="store_true",
        help="Also query billing linkage for each project",
    )
    p_setp = subparsers.add_parser(
        "set-project",
        parents=[common],
        help="Set the default active gcloud project",
    )
    p_setp.add_argument("project_id", help="Target GCP project ID")
    p_setp.add_argument("--dry-run", action="store_true")

    p_en = subparsers.add_parser(
        "enable-api",
        parents=[common],
        help="Enable Compute Engine API (compute.googleapis.com) on the active project",
    )
    p_en.add_argument("--dry-run", action="store_true")

    subparsers.add_parser(
        "presets",
        parents=[common],
        help="List recommended GCP regions and credit tiers",
    )

    p_est = subparsers.add_parser(
        "estimate",
        parents=[common],
        help="Estimate monthly VPS spend against credit tier",
    )
    p_est.add_argument("--region", default="asia-east1")
    p_est.add_argument("--machine-type", default="e2-micro", choices=["e2-micro", "e2-small"])
    p_est.add_argument("--hours-per-day", type=float, default=16.0)
    p_est.add_argument("--disk-gb", type=int, default=10)
    p_est.add_argument("--disk-type", default="pd-standard", choices=list(DISK_RATES_USD_PER_GIB_MONTH))
    p_est.add_argument("--spot", action="store_true")
    p_est.add_argument("--network-tier", default="STANDARD", choices=["STANDARD", "PREMIUM"])
    p_est.add_argument("--egress-gb", type=float, default=50.0)
    p_est.add_argument("--credit", type=float, default=10.0)
    p_est.add_argument("--non-china-egress", action="store_true")

    p_create = subparsers.add_parser(
        "create",
        parents=[common],
        help="Create a cost-safe Compute Engine VM",
    )
    p_create.add_argument("--name", required=True, help="VM instance name (RFC1035 lowercase)")
    p_create.add_argument("--region", default="asia-east1")
    p_create.add_argument("--zone", help="Exact zone (defaults to preset zone)")
    p_create.add_argument("--machine-type", default="e2-micro")
    p_create.add_argument("--disk-gb", type=int, default=10)
    p_create.add_argument("--disk-type", default="pd-standard")
    p_create.add_argument("--network-tier", default="STANDARD")
    p_create.add_argument("--image-family", default="debian-12")
    p_create.add_argument("--image-project", default="debian-cloud")
    p_create.add_argument("--spot", action="store_true", help="Create Spot VM (cheaper, preemptible)")
    p_create.add_argument("--schedule", help="Existing regional Instance Schedule policy name")
    p_create.add_argument("--tags", help="Comma-separated network tags")
    p_create.add_argument("--allow-premium", action="store_true", help="Override safety lock for PREMIUM tier")
    p_create.add_argument(
        "--allow-non-standard-disk",
        action="store_true",
        help="Override safety lock for non-pd-standard boot disk",
    )
    p_create.add_argument("--dry-run", action="store_true", help="Preview gcloud command without executing")

    p_list = subparsers.add_parser("list", parents=[common], help="List Compute Engine instances")
    p_list.add_argument("--managed-only", action="store_true", help="Show only gcp-vps-skill managed VMs")

    for act in ("start", "stop", "delete"):
        p_act = subparsers.add_parser(act, parents=[common], help=f"{act.capitalize()} a VM instance")
        p_act.add_argument("instance", help="VM instance name")
        p_act.add_argument("--zone", help="VM zone (auto-resolved if omitted)")
        p_act.add_argument("--dry-run", action="store_true")

    p_sw = subparsers.add_parser(
        "switch-region",
        parents=[common],
        help="Stop other running managed VMs and start (or create) one in target region",
    )
    p_sw.add_argument("--target-region", required=True)
    p_sw.add_argument("--target-zone")
    p_sw.add_argument("--target-name")
    p_sw.add_argument("--create-if-missing", action="store_true")
    p_sw.add_argument("--stop-all-running", action="store_true", help="Also stop unmanaged running VMs")
    p_sw.add_argument("--machine-type", default="e2-micro")
    p_sw.add_argument("--disk-gb", type=int, default=10)
    p_sw.add_argument("--image-family", default="debian-12")
    p_sw.add_argument("--image-project", default="debian-cloud")
    p_sw.add_argument("--spot", action="store_true")
    p_sw.add_argument("--schedule")
    p_sw.add_argument("--dry-run", action="store_true")

    p_sched = subparsers.add_parser(
        "schedule",
        parents=[common],
        help="Manage native Compute Engine Instance Schedules",
    )
    sched_sub = p_sched.add_subparsers(dest="schedule_action", required=True)

    sched_sub.add_parser("list", parents=[common], help="List Instance Schedule resource policies")

    p_sc = sched_sub.add_parser(
        "create",
        parents=[common],
        help="Create a regional Instance Schedule policy",
    )
    p_sc.add_argument("--name", required=True)
    p_sc.add_argument("--region", required=True)
    p_sc.add_argument("--start-cron", help='Start CRON expression, e.g. "0 8 * * *"')
    p_sc.add_argument("--stop-cron", help='Stop CRON expression, e.g. "0 1 * * *"')
    p_sc.add_argument("--timezone", default="Asia/Shanghai")
    p_sc.add_argument("--description", default="Managed by gcp-vps-skill")
    p_sc.add_argument("--dry-run", action="store_true")

    for bind_act in ("attach", "detach"):
        p_sb = sched_sub.add_parser(
            bind_act,
            parents=[common],
            help=f"{bind_act.capitalize()} schedule to a VM",
        )
        p_sb.add_argument("--policy", required=True)
        p_sb.add_argument("--instance", required=True)
        p_sb.add_argument("--zone")
        p_sb.add_argument("--dry-run", action="store_true")

    p_sd = sched_sub.add_parser(
        "delete",
        parents=[common],
        help="Delete a regional Instance Schedule policy",
    )
    p_sd.add_argument("--name", required=True)
    p_sd.add_argument("--region", required=True)
    p_sd.add_argument("--dry-run", action="store_true")

    p_sg = sched_sub.add_parser(
        "grant-iam",
        parents=[common],
        help="Grant required instanceAdmin.v1 role to the Compute Engine Service Agent",
    )
    p_sg.add_argument("--dry-run", action="store_true")

    subparsers.add_parser(
        "audit",
        parents=[common],
        help="Audit GCP project for cost leaks and billing traps",
    )

    return parser


def dispatch(args: argparse.Namespace, runner: GcloudRunner) -> dict[str, Any]:
    cmd = args.command
    if cmd == "doctor":
        return cmd_doctor(runner, args)
    if cmd == "projects":
        return cmd_projects(runner, args)
    if cmd == "set-project":
        return cmd_set_project(runner, args)
    if cmd == "enable-api":
        return cmd_enable_api(runner, args)
    if cmd == "presets":
        return cmd_presets(runner, args)
    if cmd == "estimate":
        return cmd_estimate(runner, args)
    if cmd == "create":
        return cmd_create(runner, args)
    if cmd == "list":
        return cmd_list(runner, args)
    if cmd in {"start", "stop", "delete"}:
        return cmd_lifecycle(runner, args, cmd)
    if cmd == "switch-region":
        return cmd_switch_region(runner, args)
    if cmd == "schedule":
        sa = args.schedule_action
        if sa == "list":
            return cmd_schedule_list(runner, args)
        if sa == "create":
            return cmd_schedule_create(runner, args)
        if sa == "attach":
            return cmd_schedule_bind(runner, args, attach=True)
        if sa == "detach":
            return cmd_schedule_bind(runner, args, attach=False)
        if sa == "delete":
            return cmd_schedule_delete(runner, args)
        if sa == "grant-iam":
            return cmd_schedule_grant_iam(runner, args)
    if cmd == "audit":
        return cmd_audit(runner, args)
    raise GcpVpsError(f"未知子命令: {cmd}")


def main(argv: Sequence[str] | None = None, runner: GcloudRunner | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    active_runner = runner or GcloudRunner(project=args.project)
    if args.project:
        active_runner.project = args.project

    try:
        result = dispatch(args, active_runner)
    except GcpVpsError as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        else:
            print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_human(args.command, result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
