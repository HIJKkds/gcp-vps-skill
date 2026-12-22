#!/usr/bin/env python3
"""Zero-dependency Python controller wrapping the official `gcloud` CLI
to manage personal Google Cloud Compute Engine VPS instances with cost-safe guardrails.
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import hashlib
import ipaddress
import json
import math
import os
import pathlib
import re
import shutil
import socket
import ssl
import subprocess
import sys
import urllib.parse
from typing import Any, Callable, Sequence

_SCRIPT_DIR = str(pathlib.Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

import client_tools  # noqa: E402
import vps_ops  # noqa: E402

MANAGED_LABEL_KEY = "managed-by"
MANAGED_LABEL_VALUE = "gcp-vps-skill"
PRICING_AS_OF = "2026-12-22"
HOURS_PER_MONTH = 730.0
EXTERNAL_IPV4_HOURLY_USD = 0.005
SPOT_EXTERNAL_IPV4_HOURLY_USD = 0.0025
UNUSED_STATIC_IP_HOURLY_USD = 0.01
STANDARD_FREE_EGRESS_GIB = 200.0
STANDARD_EGRESS_TIER1_CAP_GIB = 10240.0
PREMIUM_WORLDWIDE_FREE_EGRESS_GIB = 1.0
ALWAYS_FREE_DISK_GIB = 30.0
DEFAULT_GCLOUD_TIMEOUT_SEC = 120.0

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
    pd_standard_monthly_usd_per_gib: float
    standard_egress_overage_usd_per_gib: float
    notes: str


REGION_PRESETS: dict[str, RegionPreset] = {
    "asia-east1": RegionPreset(
        region="asia-east1",
        short_code="tw",
        label="Taiwan (Changhua)",
        default_zone="asia-east1-b",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.009698985,
        e2_small_hourly_usd=0.01939797,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0098,
        pd_standard_monthly_usd_per_gib=0.04,
        standard_egress_overage_usd_per_gib=0.11,
        notes="Low-latency Asia primary",
    ),
    "asia-east2": RegionPreset(
        region="asia-east2",
        short_code="hk",
        label="Hong Kong",
        default_zone="asia-east2-a",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.011720168,
        e2_small_hourly_usd=0.023440336,
        spot_e2_micro_hourly_usd=0.0058,
        spot_e2_small_hourly_usd=0.0116,
        pd_standard_monthly_usd_per_gib=0.0498,
        standard_egress_overage_usd_per_gib=0.11,
        notes="Lowest physical latency for South China (AI region restrictions apply)",
    ),
    "asia-northeast1": RegionPreset(
        region="asia-northeast1",
        short_code="jp",
        label="Tokyo, Japan",
        default_zone="asia-northeast1-b",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.010745715,
        e2_small_hourly_usd=0.02149143,
        spot_e2_micro_hourly_usd=0.0054,
        spot_e2_small_hourly_usd=0.0108,
        pd_standard_monthly_usd_per_gib=0.052,
        standard_egress_overage_usd_per_gib=0.11,
        notes="Stable Asia primary",
    ),
    "asia-southeast1": RegionPreset(
        region="asia-southeast1",
        short_code="sg",
        label="Singapore",
        default_zone="asia-southeast1-b",
        always_free_eligible=False,
        e2_micro_hourly_usd=0.010333268,
        e2_small_hourly_usd=0.020666536,
        spot_e2_micro_hourly_usd=0.0052,
        spot_e2_small_hourly_usd=0.0104,
        pd_standard_monthly_usd_per_gib=0.044,
        standard_egress_overage_usd_per_gib=0.11,
        notes="Southeast Asia / backup Asia node",
    ),
    "us-west1": RegionPreset(
        region="us-west1",
        short_code="usw1",
        label="Oregon, USA",
        default_zone="us-west1-b",
        always_free_eligible=True,
        e2_micro_hourly_usd=0.008378,
        e2_small_hourly_usd=0.016756,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0085,
        pd_standard_monthly_usd_per_gib=0.04,
        standard_egress_overage_usd_per_gib=0.085,
        notes="US Always Free eligible (IPv4 still billed)",
    ),
    "us-central1": RegionPreset(
        region="us-central1",
        short_code="usc1",
        label="Iowa, USA",
        default_zone="us-central1-a",
        always_free_eligible=True,
        e2_micro_hourly_usd=0.008378,
        e2_small_hourly_usd=0.016756,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0085,
        pd_standard_monthly_usd_per_gib=0.04,
        standard_egress_overage_usd_per_gib=0.085,
        notes="US Always Free eligible (IPv4 still billed)",
    ),
    "us-east1": RegionPreset(
        region="us-east1",
        short_code="use1",
        label="South Carolina, USA",
        default_zone="us-east1-b",
        always_free_eligible=True,
        e2_micro_hourly_usd=0.008378,
        e2_small_hourly_usd=0.016756,
        spot_e2_micro_hourly_usd=0.0050,
        spot_e2_small_hourly_usd=0.0085,
        pd_standard_monthly_usd_per_gib=0.04,
        standard_egress_overage_usd_per_gib=0.085,
        notes="US Always Free eligible (IPv4 still billed)",
    ),
}

ALWAYS_FREE_REGIONS = {
    r for r, preset in REGION_PRESETS.items() if preset.always_free_eligible
}


class GcpVpsError(RuntimeError):
    """Domain or CLI error with actionable user message."""

class GcpVpsTimeout(GcpVpsError):
    """A remote operation may still be running after the local process exits."""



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
        timeout_sec: float | None = None,
    ) -> None:
        self.project = project
        self._exec_func = exec_func
        self._gcloud_bin = gcloud_bin
        if timeout_sec is not None:
            self.timeout_sec = timeout_sec
        else:
            env_timeout = os.environ.get("GCPVPS_GCLOUD_TIMEOUT", "").strip()
            try:
                parsed_t = float(env_timeout) if env_timeout else DEFAULT_GCLOUD_TIMEOUT_SEC
                self.timeout_sec = parsed_t if (math.isfinite(parsed_t) and parsed_t > 0) else DEFAULT_GCLOUD_TIMEOUT_SEC
            except ValueError:
                self.timeout_sec = DEFAULT_GCLOUD_TIMEOUT_SEC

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
        timeout_sec: float | None = None,
    ) -> CommandResult:
        argv = self.build_argv(args, include_project=include_project)
        safe_cmd = client_tools.sanitize_text(" ".join(argv))
        effective_timeout = timeout_sec if timeout_sec is not None else self.timeout_sec
        if self._exec_func is not None:
            result = self._exec_func(argv)
        else:
            env = os.environ.copy()
            env["CLOUDSDK_CORE_DISABLE_PROMPTS"] = "1"
            try:
                completed = subprocess.run(
                    argv,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=effective_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                raise GcpVpsTimeout(
                    f"gcloud 命令执行超时（>{effective_timeout:.0f}s）：{safe_cmd}\n"
                    "请检查当前网络/代理连通性（可先运行 `python gcpvps.py doctor`），或通过环境变量 `GCPVPS_GCLOUD_TIMEOUT` 调整超时时间。"
                ) from exc
            result = CommandResult(
                returncode=completed.returncode,
                stdout=completed.stdout,
                stderr=completed.stderr,
                argv=argv,
            )
        if check and result.returncode != 0:
            detail = client_tools.sanitize_text((result.stderr or result.stdout or "").strip())
            low = detail.lower()
            if "compute.googleapis.com" in low and (
                "not enabled" in low or "has not been used" in low
            ):
                raise GcpVpsError(
                    "当前项目尚未启用 Compute Engine API（compute.googleapis.com）。\n"
                    "请先运行 `python gcpvps.py enable-api`（或在控制台启用 Compute Engine API）后再重试。"
                )
            if "quota_exceeded" in low or ("quota" in low and "exceeded" in low):
                raise GcpVpsError(
                    "目标区域配额不足（常见于新账号或未完成结算验证导致区域 IPv4 / CPU 配额为 0）。\n"
                    "请运行 `python gcpvps.py preflight --region <区域>` 查看具体配额，或更换其他区域 / 检查控制台结算状态。\n"
                    f"原始报错：{detail[:350]}"
                )
            if "billing" in low and ("not enabled" in low or "must be enabled" in low or "disabled" in low):
                raise GcpVpsError(
                    "当前项目未启用结算账号，无法创建或启用 Compute Engine 资源。\n"
                    "请先在 Google Cloud Console -> Billing 为项目绑定已领取 Google One 赠金的结算账号。"
                )
            if "remote side unexpectedly closed network connection" in low or (
                "ssh" in low and "connection refused" in low
            ):
                raise GcpVpsError(
                    "SSH 连接被远端拒绝或意外中断。\n"
                    "如果是刚刚新建/刚开机的实例，请等待 10–15 秒待系统 `sshd` 完成首次初始化后重试；"
                    "同时确认当前网络可访问外网且默认 SSH（TCP 22）未被拦截。"
                )
            raise GcpVpsError(
                f"gcloud 命令执行失败 (exit {result.returncode}): {safe_cmd}\n{detail}"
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
            safe_sample = client_tools.sanitize_text(text[:400])
            raise GcpVpsError(f"解析 gcloud JSON 输出失败: {exc}\n原始输出: {safe_sample}") from exc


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
    if not math.isfinite(hours_per_day) or not (0.0 <= hours_per_day <= 24.0):
        raise GcpVpsError("--hours-per-day 必须是 0 到 24 之间的有限数值。")
    if disk_gb < 10:
        raise GcpVpsError("--disk-gb 不能小于 10 GiB（Debian/Ubuntu 最小系统盘要求）。")
    if not math.isfinite(egress_gb) or egress_gb < 0:
        raise GcpVpsError("--egress-gb 必须是非负有限数值。")
    if not math.isfinite(credit_usd) or credit_usd < 0:
        raise GcpVpsError("--credit 必须是非负有限数值。")

    tier = network_tier.upper()
    if tier not in {"STANDARD", "PREMIUM"}:
        raise GcpVpsError("--network-tier 仅支持 STANDARD 或 PREMIUM。")

    preset = REGION_PRESETS.get(region)
    monthly_hours = round(HOURS_PER_MONTH * (hours_per_day / 24.0), 1)
    if preset is None or machine_type not in {"e2-micro", "e2-small"} or disk_type not in DISK_RATES_USD_PER_GIB_MONTH:
        reasons: list[str] = []
        if preset is None:
            reasons.append(f"未收录区域 `{region}` 的本地报价表")
        if machine_type not in {"e2-micro", "e2-small"}:
            reasons.append(f"未收录机型 `{machine_type}` 的本地报价（绝不回退套用 e2-micro 价格）")
        if disk_type not in DISK_RATES_USD_PER_GIB_MONTH:
            reasons.append(f"未收录磁盘类型 `{disk_type}` 的本地报价")
        return {
            "pricing_known": False,
            "pricing_as_of": PRICING_AS_OF,
            "region": region,
            "machine_type": machine_type,
            "spot": spot,
            "hours_per_day": hours_per_day,
            "monthly_hours": monthly_hours,
            "disk_gb": disk_gb,
            "disk_type": disk_type,
            "network_tier": tier,
            "egress_gb": egress_gb,
            "breakdown_usd": None,
            "total_usd": None,
            "credit_usd": credit_usd,
            "remaining_credit_usd": None,
            "within_credit": None,
            "warnings": [
                "无法估价：" + "；".join(reasons) + "。请前往 Google Cloud Pricing Calculator 核实实际费用，勿自动认定在赠金预算内。"
            ],
        }

    always_free_region = preset.always_free_eligible
    if machine_type == "e2-micro":
        hourly_compute = preset.spot_e2_micro_hourly_usd if spot else preset.e2_micro_hourly_usd
    else:
        hourly_compute = preset.spot_e2_small_hourly_usd if spot else preset.e2_small_hourly_usd

    always_free_compute = always_free_region and machine_type == "e2-micro" and not spot
    compute_usd = 0.0 if always_free_compute else round(hourly_compute * monthly_hours, 2)

    ipv4_hourly_rate = SPOT_EXTERNAL_IPV4_HOURLY_USD if spot else EXTERNAL_IPV4_HOURLY_USD
    ipv4_usd = round(ipv4_hourly_rate * monthly_hours, 2)

    billable_disk_gb = float(disk_gb)
    always_free_disk = always_free_region and disk_type == "pd-standard"
    if always_free_disk:
        billable_disk_gb = max(0.0, disk_gb - ALWAYS_FREE_DISK_GIB)
    disk_unit_rate = (
        preset.pd_standard_monthly_usd_per_gib
        if disk_type == "pd-standard"
        else DISK_RATES_USD_PER_GIB_MONTH[disk_type]
    )
    disk_usd = round(billable_disk_gb * disk_unit_rate, 2)

    warnings: list[str] = []
    if tier == "STANDARD":
        over_gb = max(0.0, egress_gb - STANDARD_FREE_EGRESS_GIB)
        egress_rate = preset.standard_egress_overage_usd_per_gib
        egress_usd = round(over_gb * egress_rate, 2)
        if over_gb > 0:
            warnings.append(
                f"预计出站 {egress_gb:.0f} GiB 超过 Standard Tier 每结算账号每月 200 GiB 免费额度，"
                f"超出 {over_gb:.0f} GiB 按来源区 `{region}` 首档约 {egress_rate:.3f} USD/GiB 估算。"
            )
        if egress_gb > STANDARD_EGRESS_TIER1_CAP_GIB:
            warnings.append(
                "预计出站超过 10 TiB（10,240 GiB）：本地估算保守沿用 0–10 TiB 首档单价，10 TiB 以上阶梯优惠价请以 Google Cloud Pricing Calculator 为准。"
            )
    else:
        if china_egress:
            over_gb = egress_gb  # Always Free 1 GiB excludes China and Australia
            egress_rate = 0.23
            warnings.append(
                "选择了 PREMIUM 网络层级：发往中国大陆不含 1 GiB 免费额度，自第 1 字节起首档约 0.23 USD/GiB，极易耗尽赠金。"
            )
        else:
            over_gb = max(0.0, egress_gb - PREMIUM_WORLDWIDE_FREE_EGRESS_GIB)
            egress_rate = 0.12
            warnings.append(
                "选择了 PREMIUM 网络层级：不含 Standard 200 GiB 免费出站额度，建议改用 STANDARD。"
            )
        if egress_gb > STANDARD_EGRESS_TIER1_CAP_GIB:
            warnings.append(
                "预计出站超过 10 TiB：本地估算保守沿用首档单价，大流量阶梯价请以 Google Cloud Pricing Calculator 为准。"
            )
        egress_usd = round(over_gb * egress_rate, 2)

    if spot:
        warnings.append(
            "注意：Spot / 抢占式实例在 Google Cloud 开发者赠金标准排除项中，可能无法用 Google One 每月赠金抵扣（故不计算赠金结余），且不享受 Always Free；在用外部 IPv4 按 Spot 费率 0.0025 USD/小时估算。"
        )
    if disk_type != "pd-standard":
        warnings.append(f"磁盘类型为 {disk_type}，建议改用 pd-standard 以压低固定存储开支。")
    if always_free_region and machine_type == "e2-micro" and not spot:
        warnings.append(
            "美区三地（us-west1/us-central1/us-east1）按结算账号合计共享 1 台非抢占式 e2-micro 算力与 30 GB-月标准盘额度，但外部 IPv4 仍按 0.005 USD/小时计费。"
        )

    total_usd = round(compute_usd + ipv4_usd + disk_usd + egress_usd, 2)
    remaining_usd = None if spot else round(credit_usd - total_usd, 2)

    return {
        "pricing_known": True,
        "pricing_as_of": PRICING_AS_OF,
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
        "within_credit": (total_usd <= credit_usd) if not spot else None,
        "warnings": warnings,
    }


def _extract_policy_region_and_name(policy_ref: str, fallback_region: str = "") -> tuple[str, str]:
    """Parse region and name from a GCP resourcePolicy URL or bare name."""
    name = extract_tail(policy_ref)
    m = re.search(r"/regions/([^/]+)/resourcePolicies/([^/]+)$", policy_ref or "")
    if m:
        return m.group(1), m.group(2)
    return fallback_region, name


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
    boot_disk_auto_delete: bool | None = None
    attached_disks: list[dict[str, Any]] = []
    for disk in raw.get("disks") or []:
        size_raw = disk.get("diskSizeGb")
        size_gb = int(size_raw) if size_raw is not None else None
        disk_name = extract_tail(disk.get("source", "")) or disk.get("deviceName", "")
        is_boot = bool(disk.get("boot"))
        auto_del = bool(disk["autoDelete"]) if "autoDelete" in disk else None
        attached_disks.append(
            {
                "source": disk.get("source"),
                "name": disk_name,
                "device_name": disk.get("deviceName", ""),
                "boot": is_boot,
                "size_gb": size_gb,
                "auto_delete": auto_del,
            }
        )
        if is_boot and boot_disk_name is None:
            boot_disk_gb = size_gb
            boot_disk_name = disk_name
            boot_disk_auto_delete = auto_del

    labels = raw.get("labels") or {}
    raw_policies = list(raw.get("resourcePolicies") or [])
    policies = [extract_tail(p) for p in raw_policies]
    resource_policies = []
    for p in raw_policies:
        p_reg, p_name = _extract_policy_region_and_name(p, fallback_region=region)
        resource_policies.append({"region": p_reg, "name": p_name, "raw": p})
    tags = list((raw.get("tags") or {}).get("items") or [])

    return {
        "id": str(raw.get("id") or ""),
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
        "boot_disk_auto_delete": boot_disk_auto_delete,
        "disks": attached_disks,
        "tags": tags,
        "schedules": policies,
        "resource_policies": resource_policies,
        "networks": [extract_tail(n["network"]) for n in raw.get("networkInterfaces", []) if n.get("network")],
        "managed": labels.get(MANAGED_LABEL_KEY) == MANAGED_LABEL_VALUE,
    }


def analyze_audit(
    instances: list[dict[str, Any]],
    disks: list[dict[str, Any]],
    addresses: list[dict[str, Any]],
    *,
    schedule_iam_granted: bool | None = None,
) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    norm_instances = [normalize_instance(i) for i in instances]

    running_instances = [i for i in norm_instances if i["status"] == "RUNNING"]
    any_scheduled = any(bool(i["schedules"]) for i in norm_instances)
    if any_scheduled and schedule_iam_granted is False:
        findings.append(
            {
                "severity": "HIGH",
                "code": "SCHEDULE_IAM_MISSING",
                "resource": "compute-service-agent",
                "message": "已有实例挂载了定时开关机策略，但 Compute Engine Service Agent 尚未授予 `compute.instances.start`/`stop` 权限，到点时会静默失效！请运行 `python gcpvps.py schedule grant-iam` 查看最小权限自定义角色或管理员授权命令。",
            }
        )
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
                    "message": "实例绑定了静态外部 IPv4；即使实例关机，只要仍绑定着机器就会继续按 0.005 USD/小时收费，若解绑或删机后未释放（RESERVED）则会涨到 0.01 USD/小时。建议改用临时 IP。",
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


def _preview_cmd(runner: GcloudRunner, args: Sequence[str], *, include_project: bool = True) -> list[str]:
    """Build preview command that matches the exact gcloud argv including --project."""
    cmd = ["gcloud", *args]
    if include_project and runner.project and "--project" not in args and not any(
        a.startswith("--project=") for a in args
    ):
        cmd.append(f"--project={runner.project}")
    return cmd


def _probe_tcp(host: str, port: int, timeout: float) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port}"
    except OSError as exc:
        return False, client_tools.sanitize_text(str(exc))


def _probe_http_proxy_connect(
    proxy_host: str,
    proxy_port: int,
    target_host: str,
    target_port: int,
    timeout: float,
    *,
    tls: bool = False,
    username: str | None = None,
    password: str | None = None,
) -> tuple[bool, str]:
    """Send CONNECT only after validating an HTTPS proxy's certificate."""
    if username is not None and not tls:
        return False, "拒绝向明文 HTTP 代理发送认证信息，请使用 HTTPS 代理或无认证的本地代理"
    try:
        with socket.create_connection((proxy_host, proxy_port), timeout=timeout) as raw:
            if tls:
                context = ssl.create_default_context()
                try:
                    sock = context.wrap_socket(raw, server_hostname=proxy_host)
                except (AttributeError, ValueError):
                    return False, "无法建立经过验证的代理 TLS 连接"
            else:
                sock = raw
            with sock:
                sock.settimeout(timeout)
                req_lines = [
                    f"CONNECT {target_host}:{target_port} HTTP/1.1",
                    f"Host: {target_host}:{target_port}",
                    "Proxy-Connection: Keep-Alive",
                ]
                if username is not None:
                    raw_cred = f"{urllib.parse.unquote(username)}:{urllib.parse.unquote(password or '')}".encode("utf-8")
                    b64 = base64.b64encode(raw_cred).decode("ascii")
                    req_lines.append(f"Proxy-Authorization: Basic {b64}")
                req_lines.extend(["", ""])
                sock.sendall("\r\n".join(req_lines).encode("ascii"))
                resp = sock.recv(512).decode("latin-1", errors="replace")
                first_line = resp.splitlines()[0].strip() if resp else ""
                parts = first_line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    code = int(parts[1])
                    if 200 <= code < 300:
                        return True, f"HTTP {code}"
                    return False, f"代理拒绝转发（HTTP {code}）"
            return False, "代理未返回有效 HTTP CONNECT 响应"
    except OSError as exc:
        return False, client_tools.sanitize_text(str(exc))


def check_google_api_reachability(
    host: str = "oauth2.googleapis.com",
    port: int = 443,
    timeout: float = 4.0,
) -> tuple[bool, str]:
    """Verify actual timed connectivity to configured proxy (including HTTP CONNECT forwarding)
    or Google API endpoint. Never echoes proxy credentials in output.
    """
    for env_key in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            safe_url = client_tools.redact_proxy_url(raw)
            candidate = raw if "://" in raw else f"http://{raw}"
            try:
                parsed = urllib.parse.urlsplit(candidate)
                p_host = parsed.hostname
                p_scheme = (parsed.scheme or "http").lower()
                p_port = parsed.port or (443 if p_scheme == "https" else 80)
            except ValueError:
                return False, f"终端代理 {env_key} 格式无效（已脱敏）"
            if not p_host:
                return False, f"终端代理 {env_key} 缺少主机地址（已脱敏）"
            ok, err = _probe_tcp(p_host, p_port, timeout)
            if not ok:
                return False, f"终端代理 {env_key} ({safe_url}) 无法连通 ({err})"
            if p_scheme in {"http", "https"}:
                fwd_ok, fwd_detail = _probe_http_proxy_connect(
                    p_host,
                    p_port,
                    host,
                    port,
                    timeout,
                    tls=p_scheme == "https",
                    username=parsed.username,
                    password=parsed.password,
                )
                if not fwd_ok:
                    return False, f"终端代理 {env_key} ({safe_url}) 端口可达但无法转发至 {host}:{port} ({fwd_detail})"
                return True, f"终端代理 {env_key} ({safe_url}) 可正常转发至 {host}:{port} ({fwd_detail})"
            return True, f"已配置终端代理 {env_key} ({safe_url}) 且代理端口可达"

    ok, err = _probe_tcp(host, port, timeout)
    if ok:
        return True, f"可直连 {host}:{port}"

    local_proxy = client_tools._detect_active_local_proxy()
    if local_proxy:
        candidate = local_proxy if "://" in local_proxy else f"http://{local_proxy}"
        try:
            parsed = urllib.parse.urlsplit(candidate)
            local_port = parsed.port
        except ValueError:
            return False, "系统代理格式无效，请检查主机名和端口"
        if parsed.hostname and local_port:
            p_ok, p_err = _probe_tcp(parsed.hostname, local_port, timeout)
            if p_ok:
                fwd_ok, fwd_detail = _probe_http_proxy_connect(
                    parsed.hostname, local_port, host, port, timeout, tls=parsed.scheme == "https"
                )
                if fwd_ok:
                    return True, f"系统代理 ({local_proxy}) 可转发至 {host}:{port}，注意终端子进程可能需设置 HTTPS_PROXY 或开启 TUN"
                return False, f"无法直连 {host}:{port}，系统代理 ({local_proxy}) 端口可达但转发失败 ({fwd_detail})"
            return False, f"无法直连 {host}:{port}，且系统代理 ({local_proxy}) 不可达 ({p_err})"
    return False, f"无法连接 {host}:{port} ({err})"


def check_service_agent_iam(runner: GcloudRunner, project: str) -> dict[str, Any]:
    """Check whether Compute Engine Service Agent has a known start/stop role.
    Uses strict exact role allowlist only (never guesses by substring match).
    """
    proj_info = runner.run_json(["projects", "describe", project], include_project=False, check=False)
    if not isinstance(proj_info, dict) or not proj_info.get("projectNumber"):
        return {
            "status": "UNKNOWN",
            "granted": None,
            "detail": "无法获取 projectNumber，Service Agent 启停权限状态未知",
            "fix": "请确认具备 resourcemanager.projects.get 权限，或在控制台手动核验 Compute Engine Service Agent 权限",
        }
    project_number = str(proj_info["projectNumber"])
    member = f"serviceAccount:service-{project_number}@compute-system.iam.gserviceaccount.com"
    policy = runner.run_json(["projects", "get-iam-policy", project], include_project=False, check=False)
    if not isinstance(policy, dict):
        return {
            "status": "UNKNOWN",
            "granted": None,
            "member": member,
            "detail": "无权读取项目 IAM 策略，无法确认 Service Agent 是否具备启停权限",
            "fix": "请由项目管理员在控制台核验该 Service Agent 是否具备 compute.instances.start 与 compute.instances.stop 权限",
        }
    accepted_roles = {
        "roles/compute.instanceAdmin.v1",
        "roles/compute.instanceAdmin",
        "roles/compute.admin",
        "roles/editor",
        "roles/owner",
    }
    granted_roles: list[str] = []
    custom_roles: list[str] = []
    conditional_roles: list[str] = []
    for binding in policy.get("bindings") or []:
        role = binding.get("role", "")
        members = binding.get("members") or []
        if member not in members:
            continue
        has_condition = bool(binding.get("condition"))
        if role in accepted_roles:
            if has_condition:
                conditional_roles.append(role)
            else:
                granted_roles.append(role)
        elif role.startswith("projects/") or role.startswith("organizations/"):
            # Resolve explicit custom grants, including the suggested two-permission role.
            parts = role.split("/")
            if not has_condition and len(parts) == 4 and parts[2] == "roles":
                scope = "--project" if parts[0] == "projects" else "--organization"
                info = runner.run_json(
                    ["iam", "roles", "describe", parts[3], f"{scope}={parts[1]}"],
                    include_project=False, check=False,
                )
                if (isinstance(info, dict) and info.get("name") == role
                        and not info.get("deleted") and info.get("stage") != "DISABLED"
                        and {"compute.instances.start", "compute.instances.stop"}.issubset(
                            info.get("includedPermissions") or []
                        )):
                    granted_roles.append(role)
                    continue
            custom_roles.append(role)
        elif has_condition:
            conditional_roles.append(role)

    if granted_roles:
        return {
            "status": "OK",
            "granted": True,
            "member": member,
            "roles": granted_roles,
            "detail": f"{member} 已具备 {', '.join(granted_roles)}",
        }
    if custom_roles or conditional_roles:
        extra = ", ".join(custom_roles + conditional_roles)
        return {
            "status": "UNKNOWN",
            "granted": None,
            "member": member,
            "roles": custom_roles + conditional_roles,
            "detail": f"{member} 绑定了自定义或条件角色（{extra}），无法仅凭角色名判定是否含 compute.instances.start/stop，请在控制台或首次触发日志中复核",
            "fix": "确认该自定义/条件角色包含 compute.instances.start 与 compute.instances.stop，并在首次定时触发后核对云端审计日志",
        }
    return {
        "status": "FAIL",
        "granted": False,
        "member": member,
        "roles": [],
        "detail": f"{member} 尚未授予启停实例所需权限（挂定时开关机后会静默失效）",
        "fix": "运行 `python gcpvps.py schedule grant-iam` 查看最小权限自定义角色或管理员授权命令",
    }


def check_region_quotas(runner: GcloudRunner, region: str) -> dict[str, Any]:
    """Check CPUS and IN_USE_ADDRESSES remaining quota in target region before provisioning."""
    info = runner.run_json(["compute", "regions", "describe", region], check=False)
    if not isinstance(info, dict):
        return {
            "status": "UNKNOWN",
            "region": region,
            "detail": f"无法查询区域 `{region}` 配额（请确认地区名拼写正确、Compute Engine API 已启用且具备读取权限）",
            "fix": "检查区域拼写与 compute.regions.get 权限后重试",
        }
    quotas = {q.get("metric"): q for q in (info.get("quotas") or []) if isinstance(q, dict)}
    required_metrics = ("CPUS", "IN_USE_ADDRESSES")
    missing_metrics: list[str] = []
    issues: list[str] = []
    summary_parts: list[str] = []
    for metric in required_metrics:
        q = quotas.get(metric)
        if not q or q.get("limit") is None or q.get("usage") is None:
            missing_metrics.append(metric)
            continue
        try:
            limit = float(q["limit"])
            usage = float(q["usage"])
        except (TypeError, ValueError):
            missing_metrics.append(metric)
            continue
        if not (math.isfinite(limit) and math.isfinite(usage)):
            missing_metrics.append(metric)
            continue
        remaining = limit - usage
        summary_parts.append(f"{metric} 剩余 {remaining:.0f}/{limit:.0f}")
        if remaining < 1.0:
            issues.append(f"{metric} 可用余量不足（剩余 {remaining:.0f}/{limit:.0f}）")
    if issues:
        return {
            "status": "FAIL",
            "region": region,
            "detail": f"区域 `{region}` 配额不足：{'; '.join(issues)}",
            "fix": "新账号/未完成结算验证可能出现区域 IPv4 或 CPU 配额为 0；请先核实结算状态、换其他区域或到 IAM & Admin -> Quotas 申请提额",
        }
    if missing_metrics:
        return {
            "status": "UNKNOWN",
            "region": region,
            "detail": f"区域 `{region}` 配额返回不完整，缺少必需指标：{', '.join(missing_metrics)}",
            "fix": "请检查 compute.regions.get 权限或在 Google Cloud Console -> IAM & Admin -> Quotas 手动核验该区 CPUS 与 IN_USE_ADDRESSES 配额",
        }
    return {
        "status": "OK",
        "region": region,
        "detail": f"区域 `{region}` 配额充足（{', '.join(summary_parts)}）",
    }


def cmd_doctor(
    runner: GcloudRunner,
    _args: argparse.Namespace,
    *,
    network_checker: Callable[[], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    net_ok, net_detail = (network_checker or check_google_api_reachability)()
    checks.append(
        {
            "name": "google_network",
            "status": "OK" if net_ok else "FAIL",
            "detail": net_detail,
            "fix": None if net_ok else "当前网络无法访问 Google API，请先开启可用的本地代理/TUN 模式再继续",
        }
    )

    binary = runner.find_binary()
    if not binary:
        checks.append(
            {
                "name": "gcloud_cli",
                "status": "FAIL",
                "detail": "未在 PATH 或默认目录找到 gcloud CLI",
                "fix": "Windows: winget install --id Google.CloudSDK --exact (会弹 UAC 授权，约需 3–6 分钟) | macOS: brew install --cask google-cloud-sdk",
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
                "fix": "运行 `gcloud auth login`（注意登录开通了 Google One AI 赠金的那个 Google 账号）",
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
                "fix": "先运行 `python gcpvps.py projects --with-billing` 查看哪个项目绑了结算，再运行 `python gcpvps.py set-project <PROJECT_ID>`",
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
                else "当前项目未启用结算（无法开通 Compute Engine 或抵扣 Google One 赠金）",
                "fix": None
                if enabled
                else f"打开 https://console.cloud.google.com/billing/linkedaccount?project={project} 绑定已领取赠金的结算账号（或换用其他已绑结算的项目）",
            }
        )
    else:
        checks.append(
            {
                "name": "billing_enabled",
                "status": "UNKNOWN",
                "detail": "无法通过 CLI 读取结算状态（可能缺少 billing.resourceAssociations.list 权限，需人工在控制台确认）",
                "fix": f"打开 https://console.cloud.google.com/billing/linkedaccount?project={project} 人工核实已绑定含赠金的结算账号",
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
                "detail": "Compute Engine API 未启用（建机和查实例前必须启用）",
                "fix": "运行 `python gcpvps.py enable-api`（首次启用约需 30–60 秒）",
            }
        )

    ok = all(c["status"] == "OK" for c in checks)
    return {"ok": ok, "project": project, "checks": checks}


def cmd_preflight(
    runner: GcloudRunner,
    args: argparse.Namespace,
    *,
    network_checker: Callable[[], tuple[bool, str]] | None = None,
) -> dict[str, Any]:
    """Comprehensive eligibility & prerequisite check before provisioning or scheduling.
    Distinguishes OK / FAIL / UNKNOWN; any required gate that is FAIL or UNKNOWN blocks ready_to_provision.
    """
    base = cmd_doctor(runner, args, network_checker=network_checker)
    checks: list[dict[str, Any]] = list(base["checks"])
    project = base.get("project")

    compute_ok = any(c["name"] == "compute_api" and c["status"] == "OK" for c in checks)
    if args.region:
        if compute_ok:
            q_res = check_region_quotas(runner, args.region)
            checks.append(
                {
                    "name": f"region_quota({args.region})",
                    "status": q_res["status"],
                    "detail": q_res["detail"],
                    "fix": q_res.get("fix"),
                }
            )
        else:
            checks.append(
                {
                    "name": f"region_quota({args.region})",
                    "status": "UNKNOWN",
                    "detail": "Compute Engine API 尚未启用，暂无法查询区域配额",
                    "fix": "先启用 API 后再检查区域配额",
                }
            )

    if project and (args.for_schedule or compute_ok):
        iam_res = check_service_agent_iam(runner, project)
        status = iam_res["status"]
        if not args.for_schedule and status == "FAIL":
            status = "WARN"  # Only advisory when user is not configuring schedules
        checks.append(
            {
                "name": "schedule_service_agent_iam",
                "status": status,
                "detail": iam_res["detail"],
                "fix": iam_res.get("fix"),
            }
        )

    if not getattr(args, "skip_client_detect", False):
        client_info = client_tools.detect_local_clients()
        checks.append(
            {
                "name": "local_client_status",
                "status": "OK" if client_info["has_existing_client"] else "INFO",
                "detail": client_info["advice"],
            }
        )

    required_names = {
        "google_network",
        "gcloud_cli",
        "gcloud_auth",
        "active_project",
        "billing_enabled",
        "compute_api",
    }
    if args.region:
        required_names.add(f"region_quota({args.region})")
    if args.for_schedule:
        required_names.add("schedule_service_agent_iam")

    blockers = [
        c
        for c in checks
        if c["name"] in required_names and c["status"] in {"FAIL", "UNKNOWN"}
    ]
    return {
        "ok": len(blockers) == 0,
        "ready_to_provision": len(blockers) == 0,
        "project": project,
        "region": args.region,
        "checks": checks,
        "blockers_count": len(blockers),
        "user_reminders": [
            "确认已在同一 Google 账号下加入 Google Developer Program、到 https://me.developers.google.com/benefits 领取每月赠金并勾选自动应用到当前结算账号（Spot/抢占式实例在赠金标准排除项中）。",
            "确认已清楚 GCP 普通预算提醒不会自动停机、支出上限也不会暂停已有计算/存储开销；Standard Tier 每月 200 GiB 出站为全账号跨区共享。",
        ],
    }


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
        return {
            "dry_run": True,
            "project": runner.project,
            "service": "compute.googleapis.com",
            "command": _preview_cmd(runner, gcloud_args),
        }
    runner.run(gcloud_args)
    return {"dry_run": False, "project": runner.project, "service": "compute.googleapis.com", "enabled": True}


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
    attach_default_sa: bool = False,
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
    if not attach_default_sa:
        gcloud_args.extend(["--no-service-account", "--no-scopes"])
    if spot:
        gcloud_args.extend(
            ["--provisioning-model=SPOT", "--instance-termination-action=STOP"]
        )
    if schedule:
        gcloud_args.append(f"--resource-policies={schedule}")
    if tags:
        gcloud_args.append(f"--tags={tags}")
    return gcloud_args, resolved_region, resolved_zone


def _check_provisioning(
    runner: GcloudRunner, region: str, args: argparse.Namespace, *, pricing_known: bool
) -> None:
    if not pricing_known and not args.accept_unknown_price:
        raise GcpVpsError(
            "当前组合无法估价，建机已暂停。请先核实报价，用户确认后才可追加 --accept-unknown-price。"
        )
    result = cmd_preflight(
        runner, argparse.Namespace(region=region, for_schedule=bool(args.schedule), skip_client_detect=True)
    )
    if not result["ready_to_provision"]:
        reasons = [
            f"{x['name']} ({x['status']}): {x['detail']}" for x in result["checks"]
            if x["status"] in {"FAIL", "UNKNOWN"}
            and (args.schedule or x["name"] != "schedule_service_agent_iam")
        ]
        raise GcpVpsError("建机前检查未通过，未创建实例。\n" + "\n".join(reasons))


def cmd_create(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    project = _resolve_active_project(runner) if runner.project or not args.dry_run else runner.project
    if not project:
        # Try to read default project for accurate dry-run preview without hard-failing offline tests
        if runner.find_binary():
            res = runner.run(["config", "get-value", "project"], include_project=False, check=False)
            val = res.stdout.strip()
            if val and val != "(unset)":
                runner.project = val
                project = val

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
        attach_default_sa=getattr(args, "attach_default_sa", False),
    )

    est_16h = estimate_monthly_cost(
        region=resolved_region,
        machine_type=args.machine_type,
        hours_per_day=16.0,
        disk_gb=args.disk_gb,
        disk_type=args.disk_type,
        spot=args.spot,
        network_tier=args.network_tier,
    )
    est_24h = estimate_monthly_cost(
        region=resolved_region,
        machine_type=args.machine_type,
        hours_per_day=24.0,
        disk_gb=args.disk_gb,
        disk_type=args.disk_type,
        spot=args.spot,
        network_tier=args.network_tier,
    )
    if est_16h["pricing_known"] and est_24h["pricing_known"]:
        est_summary: dict[str, Any] | None = {
            "16h_per_day": est_16h["total_usd"],
            "24h_per_day": est_24h["total_usd"],
            "pricing_as_of": PRICING_AS_OF,
        }
    else:
        est_summary = None

    preview_cmd = _preview_cmd(runner, gcloud_args)
    if args.dry_run:
        return {
            "dry_run": True,
            "project": project,
            "region": resolved_region,
            "zone": resolved_zone,
            "command": preview_cmd,
            "pricing_known": est_summary is not None,
            "estimated_monthly_usd": est_summary,
            "warnings": est_16h.get("warnings") or [],
        }

    # Pre-check idempotency (fail closed on permission/network errors to avoid blind duplicate billing)
    desc_res = runner.run(
        ["compute", "instances", "describe", args.name, f"--zone={resolved_zone}", "--format=json"],
        check=False,
    )
    if desc_res.returncode == 0:
        try:
            existing = json.loads(desc_res.stdout)
        except json.JSONDecodeError:
            existing = None
        if isinstance(existing, dict) and existing.get("name") == args.name:
            raise GcpVpsError(
                f"实例 `{args.name}`（ID={existing.get('id', '?')}）已存在于 `{resolved_zone}`（项目 `{project}`），已中止避免重复建机。"
            )
        raise GcpVpsError("建机前查重返回了无效的实例信息，已中止。")
    else:
        err_low = (desc_res.stderr or desc_res.stdout or "").lower()
        is_not_found = any(
            marker in err_low
            for marker in ("was not found", "not_found", "not found", "does not exist", "http 404", " 404")
        )
        if not is_not_found:
            safe_err = client_tools.sanitize_text((desc_res.stderr or desc_res.stdout or "").strip())
            raise GcpVpsError(
                f"建机前查重失败（无法确认 `{resolved_zone}` 是否已有同名实例 `{args.name}`，已安全中止避免重复建机）：\n{safe_err[:350]}"
            )

    _check_provisioning(runner, resolved_region, args, pricing_known=est_summary is not None)
    created = runner.run_json(gcloud_args)
    inst = normalize_instance(created[0]) if isinstance(created, list) and created else {}
    return {
        "dry_run": False,
        "project": project,
        "instance": inst,
        "pricing_known": est_summary is not None,
        "estimated_monthly_usd": est_summary,
        "warnings": est_16h.get("warnings") or [],
    }


def cmd_list(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    raw_list = runner.run_json(["compute", "instances", "list"]) or []
    items = [normalize_instance(i) for i in raw_list]
    if args.managed_only:
        items = [i for i in items if i["managed"]]
    return {"instances": items}


def _require_managed_instance(
    runner: GcloudRunner,
    name: str,
    zone: str,
    *,
    allow_unmanaged: bool = False,
    action_label: str = "操作",
) -> dict[str, Any]:
    """Describe target instance and enforce managed-label isolation unless allow_unmanaged=True."""
    _resolve_active_project(runner)
    validate_instance_name(name)
    described = runner.run_json(
        ["compute", "instances", "describe", name, f"--zone={zone}"],
        check=False,
    )
    norm_target = (
        normalize_instance(described)
        if isinstance(described, dict) and described.get("name")
        else None
    )
    if norm_target is None:
        raise GcpVpsError(f"未在 `{zone}` 找到实例 `{name}`（或无权读取实例详情），无法执行{action_label}。")
    if norm_target["name"] != name or norm_target["zone"] != zone:
        raise GcpVpsError("实例详情与请求的名称或可用区不符，操作已取消。")
    if not norm_target["managed"] and not allow_unmanaged:
        raise GcpVpsError(
            f"安全护栏已拦截：实例 `{name}`（ID={norm_target['id'] or '?'}，{zone}）"
            f"不带 `{MANAGED_LABEL_KEY}={MANAGED_LABEL_VALUE}` 托管标签。"
            f"如确需对非托管实例执行{action_label}，请核对后显式追加 `--allow-unmanaged`。"
        )
    return norm_target


def _list_instance_schedule_keys(
    runner: GcloudRunner,
    *,
    strict: bool = True,
) -> set[tuple[str, str]] | None:
    """Return {(region, name)} for genuine instanceSchedulePolicy resource policies only."""
    raw = runner.run_json(["compute", "resource-policies", "list"], check=strict)
    if raw is None or not isinstance(raw, list):
        return None
    keys: set[tuple[str, str]] = set()
    for p in raw:
        if not isinstance(p, dict) or not isinstance(p.get("instanceSchedulePolicy"), dict):
            continue
        p_name = p.get("name", "")
        p_region = extract_tail(p.get("region", ""))
        if p_name:
            keys.add((p_region, p_name))
    return keys


def _plan_id(kind: str, project: str, resource_id: str, **details: Any) -> str:
    """Detect drift between preview and confirmation. This is not authorization."""
    snapshot = json.dumps([kind, project, resource_id, details], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(snapshot.encode("utf-8")).hexdigest()[:32]


def _require_delete_plan(args: argparse.Namespace, plan_id: str, resource_id: str) -> None:
    if not resource_id or not args.confirm_delete or getattr(args, "plan_id", None) != plan_id:
        raise GcpVpsError(
            "删除计划缺失、已变更或无法核实资源 ID，未执行删除。"
            "请重新 --dry-run 并核对项目、资源和影响，然后使用相同参数及 --confirm-delete --plan-id <plan_id>。"
        )


def cmd_lifecycle(
    runner: GcloudRunner, args: argparse.Namespace, action: str
) -> dict[str, Any]:
    project = _resolve_active_project(runner)
    zone = resolve_instance_zone(runner, args.instance, args.zone)
    action_labels = {"start": "开机", "stop": "关机", "delete": "删除"}
    norm_target = _require_managed_instance(
        runner,
        args.instance,
        zone,
        allow_unmanaged=getattr(args, "allow_unmanaged", False),
        action_label=action_labels.get(action, action),
    )

    keep_all_disks = getattr(args, "keep_all_disks", False)
    keep_boot_disk = getattr(args, "keep_boot_disk", False)

    gcloud_args = ["compute", "instances", action, args.instance, f"--zone={zone}"]
    if action == "delete":
        if keep_all_disks:
            gcloud_args.append("--keep-disks=all")
        elif keep_boot_disk:
            gcloud_args.append("--keep-disks=boot")
        gcloud_args.append("--quiet")

    disk_preview: list[dict[str, Any]] = []
    data_disks_at_risk: list[str] = []
    if action == "delete":
        for d in norm_target.get("disks") or []:
            is_boot = bool(d.get("boot"))
            auto_del = d.get("auto_delete")
            if keep_all_disks:
                will_delete: bool | None = False
            elif keep_boot_disk and is_boot:
                will_delete = False
            else:
                will_delete = auto_del
            entry = {
                "name": d.get("name"),
                "source": d.get("source"),
                "device_name": d.get("device_name"),
                "boot": is_boot,
                "size_gb": d.get("size_gb"),
                "auto_delete": auto_del,
                "will_delete": will_delete,
            }
            disk_preview.append(entry)
            if not is_boot and will_delete is True:
                data_disks_at_risk.append(
                    f"{d.get('name') or d.get('device_name') or '?'} ({d.get('size_gb') or '?'} GiB, autoDelete=True)"
                )

    preview_cmd = _preview_cmd(runner, gcloud_args)
    if action == "delete":
        plan_id = _plan_id(
            "delete-vm", project, norm_target["id"], name=args.instance, zone=zone,
            managed=norm_target["managed"], disks=disk_preview, command=gcloud_args,
        )
    if args.dry_run:
        out: dict[str, Any] = {
            "dry_run": True,
            "project": runner.project,
            "action": action,
            "instance": args.instance,
            "instance_id": norm_target["id"],
            "managed": norm_target["managed"],
            "zone": zone,
            "command": preview_cmd,
        }
        if action == "delete":
            out["plan_id"] = plan_id
            out["boot_disk_name"] = norm_target["boot_disk_name"]
            out["boot_disk_auto_delete"] = (
                False if (keep_boot_disk or keep_all_disks) else norm_target["boot_disk_auto_delete"]
            )
            out["attached_disks"] = disk_preview
            out["data_disks_at_risk"] = data_disks_at_risk
            if keep_all_disks:
                note = "已指定 --keep-all-disks：删除实例后将保留全部挂载磁盘（持续按月收磁盘费）。"
            elif keep_boot_disk:
                note = "已指定 --keep-boot-disk：将保留启动盘（持续按月收磁盘费）。"
                if data_disks_at_risk:
                    note += (
                        f" 警告：以下额外挂载的数据盘仍标记 autoDelete=True 且会被一并删除：{', '.join(data_disks_at_risk)}！"
                        "如需保留全部磁盘请改用 `--keep-all-disks`。"
                    )
            else:
                note = "默认随实例一并删除所有标记 autoDelete=True 的磁盘，数据不可恢复；如需保留启动盘请加 `--keep-boot-disk`，保留全部磁盘请加 `--keep-all-disks`。"
                if data_disks_at_risk:
                    note += f" 高危提示：包含额外数据盘 {', '.join(data_disks_at_risk)} 将被一并永久删除！"
            out["note"] = note
        return out

    if action == "delete" and not getattr(args, "confirm_delete", False):
        disk_hints = [
            f"{'启动盘' if d['boot'] else '数据盘'} `{d['name']}` ({d['size_gb'] or '?'}GiB, willDelete={d['will_delete']})"
            for d in disk_preview
        ]
        disk_summary = "、".join(disk_hints) if disk_hints else "关联磁盘"
        extra_risk = (
            f"\n⚠️ 额外数据盘删除警告：{', '.join(data_disks_at_risk)} 将被一并永久删除（`--keep-boot-disk` 不保护数据盘，需 `--keep-all-disks`）。"
            if data_disks_at_risk
            else ""
        )
        raise GcpVpsError(
            f"删除拦截（需二次确认）：即将永久删除项目 `{runner.project or '(default)'}` 中 `{zone}` 的实例 "
            f"`{args.instance}`（ID={norm_target['id'] or '?'}，磁盘：{disk_summary}）。{extra_risk}\n"
            "请先用 --dry-run 核对全部挂载磁盘，再显式追加 --confirm-delete --plan-id <plan_id> 执行。"
        )
    if action == "delete":
        _require_delete_plan(args, plan_id, norm_target["id"])

    runner.run(gcloud_args)
    info: dict[str, Any] = {
        "dry_run": False,
        "project": runner.project,
        "action": action,
        "instance": args.instance,
        "instance_id": norm_target["id"],
        "zone": zone,
    }
    if action == "start":
        described_after = runner.run_json(
            ["compute", "instances", "describe", args.instance, f"--zone={zone}"],
            check=False,
        )
        if isinstance(described_after, dict):
            info["instance_info"] = normalize_instance(described_after)
    return info


def cmd_switch_region(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    _resolve_active_project(runner)
    explicit_target_zone = args.target_zone
    target_region, target_zone = resolve_zone(args.target_region, explicit_target_zone)
    raw_list = runner.run_json(["compute", "instances", "list"]) or []
    instances = [normalize_instance(i) for i in raw_list]

    target_inst: dict[str, Any] | None = None
    allow_unmanaged_target = getattr(args, "allow_unmanaged_target", False)
    if args.target_name:
        matches = [
            inst
            for inst in instances
            if inst["name"] == args.target_name
            and inst["region"] == target_region
            and (explicit_target_zone is None or inst["zone"] == target_zone)
        ]
        if len(matches) > 1:
            zones = ", ".join(m["zone"] for m in matches)
            raise GcpVpsError(
                f"目标地区 `{target_region}` 存在多个同名实例 `{args.target_name}`（{zones}），请同时传入 `--target-zone`。"
            )
        if matches:
            cand = matches[0]
            if not cand["managed"] and not allow_unmanaged_target:
                raise GcpVpsError(
                    f"安全护栏已拦截：目标实例 `{cand['name']}`（{cand['zone']}）未带有托管标签 `{MANAGED_LABEL_KEY}={MANAGED_LABEL_VALUE}`。"
                    "如确需接管该实例，请显式追加 `--allow-unmanaged-target`。"
                )
            target_inst = cand
    else:
        managed_in_target = [
            inst
            for inst in instances
            if inst["region"] == target_region
            and inst["managed"]
            and (explicit_target_zone is None or inst["zone"] == target_zone)
        ]
        if len(managed_in_target) == 1:
            target_inst = managed_in_target[0]
        elif len(managed_in_target) > 1:
            names = ", ".join(f"{i['name']}({i['zone']})" for i in managed_in_target)
            raise GcpVpsError(
                f"目标地区 `{target_region}` 存在多台托管实例（{names}），请显式传入 `--target-name` 或 `--target-zone` 指定唯一目标。"
            )

    # Validate target action and conflicts BEFORE touching any old VM
    target_action = "noop"
    create_gcloud_args: list[str] | None = None
    target_name = target_inst["name"] if target_inst else (
        args.target_name
        or f"vps-{REGION_PRESETS[target_region].short_code if target_region in REGION_PRESETS else target_region}"
    )

    if target_inst is not None:
        if target_inst["status"] != "RUNNING":
            target_action = "start"
    elif args.create_if_missing:
        # Check same-name collision in target_zone BEFORE stopping or detaching any old VM
        conflicting = [
            inst for inst in instances if inst["name"] == target_name and inst["zone"] == target_zone
        ]
        if conflicting:
            c0 = conflicting[0]
            raise GcpVpsError(
                f"切区中止（避免停掉旧机后建机冲突）：目标可用区 `{target_zone}` 已存在同名实例 `{target_name}`"
                f"（ID={c0['id'] or '?'}，managed={c0['managed']}）。"
                "请改用其他 `--target-name`，或在核实该实例后显式追加 `--allow-unmanaged-target`。"
            )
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
    else:
        unmanaged_hint = [
            f"{i['name']}({i['zone']})"
            for i in instances
            if i["region"] == target_region
            and not i["managed"]
            and (explicit_target_zone is None or i["zone"] == target_zone)
        ]
        extra = (
            f"（检测到未托管实例 {', '.join(unmanaged_hint)}，默认严禁操作陌生实例）"
            if unmanaged_hint
            else ""
        )
        zone_desc = f"`{target_zone}`" if explicit_target_zone else f"`{target_region}`"
        raise GcpVpsError(
            f"目标位置 {zone_desc} 中没有已托管的 `gcp-vps-skill` 实例{extra}。"
            "若需按安全默认参数新建，请显式添加 `--create-if-missing`。"
        )

    def _is_target(inst: dict[str, Any]) -> bool:
        return target_inst is not None and inst["name"] == target_inst["name"] and inst["zone"] == target_inst["zone"]

    to_stop = [
        inst
        for inst in instances
        if inst["status"] == "RUNNING"
        and (args.stop_all_running or inst["managed"])
        and not _is_target(inst)
    ]

    keep_old_schedules = getattr(args, "keep_old_schedules", False)
    # Other managed VMs (both RUNNING and already STOPPED/TERMINATED) whose Instance Schedules
    # could wake them up the next day and cause double billing. NEVER touch unmanaged VMs' policies!
    other_managed_with_policies = [
        inst
        for inst in instances
        if inst["managed"] and not _is_target(inst) and inst.get("resource_policies")
    ]
    detach_plans: list[tuple[dict[str, Any], str]] = []
    skipped_non_schedule_policies: list[str] = []
    if not keep_old_schedules and other_managed_with_policies:
        schedule_keys = _list_instance_schedule_keys(runner, strict=True)
        if schedule_keys is None:
            raise GcpVpsError("无法核实实例时间表，未执行切区。")
        for inst in other_managed_with_policies:
            for rp in inst.get("resource_policies") or []:
                key = (rp["region"], rp["name"])
                if key in schedule_keys:
                    detach_plans.append((inst, rp["name"]))
                else:
                    skipped_non_schedule_policies.append(f"{inst['name']}:{rp['name']}")

    planned_commands: list[list[str]] = []
    for inst, policy in detach_plans:
        planned_commands.append(
            _preview_cmd(
                runner,
                [
                    "compute",
                    "instances",
                    "remove-resource-policies",
                    inst["name"],
                    f"--zone={inst['zone']}",
                    f"--resource-policies={policy}",
                ],
            )
        )
    for inst in to_stop:
        planned_commands.append(
            _preview_cmd(
                runner,
                ["compute", "instances", "stop", inst["name"], f"--zone={inst['zone']}"],
            )
        )

    if target_action == "start" and target_inst is not None:
        planned_commands.append(
            _preview_cmd(
                runner,
                [
                    "compute",
                    "instances",
                    "start",
                    target_inst["name"],
                    f"--zone={target_inst['zone']}",
                ],
            )
        )
    elif target_action == "create" and create_gcloud_args is not None:
        planned_commands.append(_preview_cmd(runner, create_gcloud_args))

    new_quote = None
    if target_action == "create":
        new_quote = estimate_monthly_cost(
            region=target_region, machine_type=args.machine_type,
            disk_gb=args.disk_gb, spot=args.spot, hours_per_day=24,
        )
    switch_warnings = [
        "切区只负责停旧机并启动/新建目标区实例，不会自动迁移磁盘、配置文件或机内数据。",
    ]
    if new_quote:
        switch_warnings.extend(new_quote["warnings"])
    if to_stop:
        switch_warnings.append(
            "旧机停机后其系统盘仍会按月收取标准磁盘费；如不再需要旧机请单独删除。"
        )
    unmanaged_stopped = [i for i in to_stop if not i["managed"]]
    if unmanaged_stopped:
        names = ", ".join(f"{i['name']}({i['zone']})" for i in unmanaged_stopped)
        switch_warnings.append(
            f"已按 --stop-all-running 计划停止未托管实例 {names}；安全护栏已保留其原有资源策略不做解绑。"
        )
    if skipped_non_schedule_policies:
        switch_warnings.append(
            f"已跳过非 Instance Schedule 的资源策略（未解绑）：{', '.join(skipped_non_schedule_policies)}。"
        )
    if keep_old_schedules and other_managed_with_policies:
        switch_warnings.append(
            "已指定 --keep-old-schedules：旧托管机定时策略未解绑，次日到达开机时间后可能自动启动造成双机扣费。"
        )

    if args.dry_run:
        return {
            "dry_run": True,
            "project": runner.project,
            "target_region": target_region,
            "target_zone": target_inst["zone"] if target_inst else target_zone,
            "detaching_schedules": [f"{i['name']}:{p}" for i, p in detach_plans],
            "stopping": [f"{i['name']} ({i['zone']})" for i in to_stop],
            "target_action": target_action,
            "target_name": target_name,
            "new_vm_24h_estimate": new_quote,
            "commands": planned_commands,
            "warnings": switch_warnings,
        }

    if new_quote:
        _check_provisioning(runner, target_region, args, pricing_known=new_quote["pricing_known"])

    detached_records: list[tuple[dict[str, Any], str]] = []
    stopped_records: list[dict[str, Any]] = []
    active_inst: dict[str, Any] = {}
    phase = "准备切区"
    actual_zone = target_inst["zone"] if target_inst else target_zone
    pending_old: tuple[dict[str, Any], str | None] | None = None
    try:
        for inst, policy in detach_plans:
            phase = f"解绑 {inst['name']}:{policy}"
            pending_old = (inst, policy)
            runner.run([
                "compute", "instances", "remove-resource-policies", inst["name"],
                f"--zone={inst['zone']}", f"--resource-policies={policy}",
            ])
            detached_records.append((inst, policy))

        for inst in to_stop:
            phase = f"停机 {inst['name']} ({inst['zone']})"
            pending_old = (inst, None)
            runner.run(["compute", "instances", "stop", inst["name"], f"--zone={inst['zone']}"])
            stopped_records.append(inst)

        pending_old = None
        phase = f"{target_action} {target_name} ({actual_zone})"
        if target_action == "start" and target_inst is not None:
            runner.run(
                ["compute", "instances", "start", target_inst["name"], f"--zone={target_inst['zone']}"]
            )
        elif target_action == "create" and create_gcloud_args is not None:
            created = runner.run_json(create_gcloud_args)
            active_inst = normalize_instance(created[0]) if isinstance(created, list) and created else {}
        elif target_inst is not None:
            active_inst = target_inst
    except (GcpVpsError, OSError) as exc:
        # A timeout may hide a completed remote operation. Check before compensating.
        rollback_notes: list[str] = []
        if isinstance(exc, GcpVpsTimeout):
            name, zone = ((pending_old[0]["name"], pending_old[0]["zone"])
                          if pending_old else (target_name, actual_zone))
            try:
                current = runner.run_json(
                    ["compute", "instances", "describe", name, f"--zone={zone}"], check=False
                )
            except (GcpVpsError, OSError):
                current = None
            live = normalize_instance(current) if isinstance(current, dict) and current.get("name") else {}
            if pending_old:
                old, timer = pending_old
                if old["id"] and live.get("id") == old["id"]:
                    if timer and timer not in live["schedules"]:
                        detached_records.append((old, timer))
                    elif not timer and live["status"] == "TERMINATED":
                        stopped_records.append(old)
            elif live.get("status") in {"RUNNING", "PROVISIONING", "STAGING", "REPAIRING"}:
                raise GcpVpsError(
                    f"{phase} 超时，目标状态为 {live['status']}。为避免双机运行，未恢复旧机及其时间表。"
                    "请核对目标状态和原计划后再操作。"
                ) from exc
            rollback_notes.append(f"{phase} 超时，请复核实例与时间表的最终状态")

        def restore(label: str, command: list[str]) -> None:
            try:
                runner.run(command)
            except (GcpVpsError, OSError) as error:
                rollback_notes.append(f"{label} 失败：{client_tools.sanitize_text(str(error))[:250]}")
            else:
                rollback_notes.append(f"{label} 成功")

        for inst in reversed(stopped_records):
            restore(f"重启 {inst['name']}({inst['zone']})", [
                "compute", "instances", "start", inst["name"], f"--zone={inst['zone']}",
            ])
        for inst, policy in reversed(detached_records):
            restore(f"重绑 {inst['name']}:{policy}", [
                "compute", "instances", "add-resource-policies", inst["name"],
                f"--zone={inst['zone']}", f"--resource-policies={policy}",
            ])
        rb_summary = "；".join(rollback_notes) if rollback_notes else "无需回滚旧机变更"
        raise GcpVpsError(
            f"切区失败（{phase}）：{client_tools.sanitize_text(str(exc))}\n自动回滚结果：{rb_summary}"
        ) from exc

    # A follow-up read failure must not roll back an acknowledged start.
    if target_action == "start" and target_inst is not None:
        try:
            described = runner.run_json(
                ["compute", "instances", "describe", target_name, f"--zone={actual_zone}"]
            )
        except (GcpVpsError, OSError):
            described = None
        if isinstance(described, dict) and described.get("name"):
            active_inst = normalize_instance(described)
        else:
            active_inst = dict(target_inst, status="UNKNOWN", external_ip=None)
            switch_warnings.append("目标已执行启动，未能读取最新状态，请核实后再操作。")

    return {
        "dry_run": False,
        "project": runner.project,
        "detached_schedules": [f"{i['name']}:{p}" for i, p in detached_records],
        "stopped": [f"{i['name']} ({i['zone']})" for i in stopped_records],
        "target_action": target_action,
        "active_instance": active_inst,
        "new_vm_24h_estimate": new_quote,
        "warnings": switch_warnings,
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
            "project": runner.project,
            "command": _preview_cmd(runner, gcloud_args),
            "iam_note": "请确保 Compute Engine Service Agent 已具备 `compute.instances.start`/`stop` 权限（可先运行 `schedule grant-iam` 预览最小权限自定义角色或管理员授权命令）。",
        }

    runner.run(gcloud_args)
    return {
        "dry_run": False,
        "project": runner.project,
        "created": args.name,
        "region": args.region,
        "timezone": args.timezone,
        "start_cron": args.start_cron,
        "stop_cron": args.stop_cron,
        "iam_note": "策略已创建。若首次配置定时开关机，请运行 `schedule grant-iam` 预览授权命令（推荐使用最小权限自定义角色，或由管理员确认后追加 `--apply`）并核对首次触发日志。",
    }


def cmd_schedule_bind(
    runner: GcloudRunner, args: argparse.Namespace, attach: bool
) -> dict[str, Any]:
    zone = resolve_instance_zone(runner, args.instance, args.zone)
    _require_managed_instance(
        runner,
        args.instance,
        zone,
        allow_unmanaged=getattr(args, "allow_unmanaged", False),
        action_label="绑定定时策略" if attach else "解绑定时策略",
    )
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
        return {
            "dry_run": True,
            "project": runner.project,
            "instance": args.instance,
            "zone": zone,
            "policy": args.policy,
            "command": _preview_cmd(runner, gcloud_args),
        }
    runner.run(gcloud_args)
    return {
        "dry_run": False,
        "project": runner.project,
        "action": "attach" if attach else "detach",
        "policy": args.policy,
        "instance": args.instance,
        "zone": zone,
    }


def cmd_schedule_delete(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    project = _resolve_active_project(runner)
    policy_info = runner.run_json(
        ["compute", "resource-policies", "describe", args.name, f"--region={args.region}"],
        check=False,
    )
    if not isinstance(policy_info, dict) or not policy_info.get("name"):
        raise GcpVpsError(
            f"未在区域 `{args.region}` 找到资源策略 `{args.name}`（或无权读取策略详情），无法删除。"
        )
    if not isinstance(policy_info.get("instanceSchedulePolicy"), dict):
        raise GcpVpsError(
            f"安全护栏已拦截：区域 `{args.region}` 的资源策略 `{args.name}` 不是 Instance Schedule"
            "（可能是磁盘快照或放置策略），禁止通过 `schedule delete` 删除。"
        )

    raw_instances = runner.run_json(["compute", "instances", "list"], check=True) or []
    attached_to: list[str] = []
    for raw_i in raw_instances:
        ni = normalize_instance(raw_i)
        for rp in ni.get("resource_policies") or []:
            if rp["name"] == args.name and rp["region"] == args.region:
                attached_to.append(f"{ni['name']} ({ni['zone']})")
                break

    gcloud_args = [
        "compute",
        "resource-policies",
        "delete",
        args.name,
        f"--region={args.region}",
        "--quiet",
    ]
    preview_cmd = _preview_cmd(runner, gcloud_args)
    policy_id = str(policy_info.get("id") or "")
    plan_id = _plan_id(
        "delete-schedule", project, policy_id, region=args.region, name=args.name,
        schedule=policy_info["instanceSchedulePolicy"], attached=sorted(attached_to),
    )
    if args.dry_run:
        return {
            "dry_run": True,
            "project": runner.project,
            "policy": args.name,
            "policy_id": policy_id,
            "plan_id": plan_id,
            "region": args.region,
            "attached_instances": attached_to,
            "command": preview_cmd,
        }
    if attached_to:
        raise GcpVpsError(
            f"策略 `{args.name}`（{args.region}）仍绑定在实例 {', '.join(attached_to)} 上，请先用 `schedule detach` 解绑后再删除。"
        )
    _require_delete_plan(args, plan_id, policy_id)
    runner.run(gcloud_args)
    return {"dry_run": False, "project": runner.project, "deleted": args.name, "region": args.region}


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
    least_privilege_commands = [
        [
            "gcloud",
            "iam",
            "roles",
            "create",
            "gcpVpsScheduler",
            f"--project={project}",
            "--title=GCP VPS Instance Scheduler",
            "--permissions=compute.instances.start,compute.instances.stop",
        ],
        [
            "gcloud",
            "projects",
            "add-iam-policy-binding",
            project,
            f"--member={member}",
            f"--role=projects/{project}/roles/gcpVpsScheduler",
        ],
    ]
    security_note = (
        "安全提示：默认只输出管理员授权命令，不自动改动项目 IAM。"
        "`roles/compute.instanceAdmin.v1` 权限覆盖项目级实例/磁盘/快照管理；如追求最小权限，推荐使用上方的自定义角色命令（仅含 start/stop）。"
        "若确认以当前管理员账号直接应用 `instanceAdmin.v1`，请显式追加 `--apply`。"
    )
    if args.dry_run or not getattr(args, "apply", False):
        return {
            "dry_run": True,
            "applied": False,
            "project": project,
            "project_number": project_number,
            "member": member,
            "role": role,
            "command": ["gcloud", *gcloud_args],
            "least_privilege_commands": least_privilege_commands,
            "note": security_note,
        }
    runner.run(gcloud_args, include_project=False)
    return {
        "dry_run": False,
        "applied": True,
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
    schedule_iam_granted: bool | None = None
    if any(i.get("resourcePolicies") for i in instances):
        try:
            proj = _resolve_active_project(runner)
            iam_res = check_service_agent_iam(runner, proj)
            schedule_iam_granted = iam_res.get("granted")
        except GcpVpsError:
            schedule_iam_granted = None
    return analyze_audit(
        instances,
        disks,
        addresses,
        schedule_iam_granted=schedule_iam_granted,
    )


def _resolve_active_project(runner: GcloudRunner) -> str:
    if runner.project:
        return runner.project
    res = runner.run(["config", "get-value", "project"], include_project=False)
    project = res.stdout.strip()
    if not project or project == "(unset)":
        raise GcpVpsError(
            "未设置默认 GCP 项目。请先运行 `python gcpvps.py projects --with-billing` 并用 `set-project` 选定项目，或传入 `--project`。"
        )
    runner.project = project
    return project


def _checked_ssh_zone(runner: GcloudRunner, args: argparse.Namespace) -> str:
    # Even diagnostics via gcloud compute ssh can update SSH metadata.
    _resolve_active_project(runner)
    zone = resolve_instance_zone(runner, args.instance, args.zone)
    _require_managed_instance(
        runner, args.instance, zone,
        allow_unmanaged=getattr(args, "allow_unmanaged", False), action_label="SSH 访问",
    )
    return zone


def cmd_ssh(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    zone = _checked_ssh_zone(runner, args)
    ssh_args = vps_ops.format_ssh_command(args.instance, zone, args.remote_command)
    if args.dry_run or not args.remote_command:
        return {
            "dry_run": True,
            "project": runner.project,
            "instance": args.instance,
            "zone": zone,
            "command": _preview_cmd(runner, ssh_args),
            "note": "未传入 `--command` 时默认输出可直接在终端执行的交互式 SSH 命令。",
        }
    res = runner.run(ssh_args)
    return {
        "dry_run": False,
        "project": runner.project,
        "instance": args.instance,
        "zone": zone,
        "stdout": res.stdout,
        "stderr": res.stderr,
    }


def cmd_bootstrap(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    enable_bbr = args.bbr
    swap_mb = args.swap
    install_vnstat = args.vnstat
    unattended_upgrades = args.unattended_upgrades
    install_fail2ban = args.fail2ban
    harden_ssh = args.harden_ssh

    if args.preset == "basic":
        enable_bbr = True
        swap_mb = swap_mb or 1024
        install_vnstat = True
        unattended_upgrades = True

    if not any([enable_bbr, swap_mb > 0, install_vnstat, unattended_upgrades, install_fail2ban, harden_ssh]):
        raise GcpVpsError(
            "请至少勾选一个初始化模块（例如 `--preset basic`，或单独传入 `--bbr`、`--swap 1024`、`--vnstat`、`--unattended-upgrades`、`--fail2ban`、`--harden-ssh`）。"
        )
    if swap_mb < 0 or swap_mb > 8192:
        raise GcpVpsError("--swap 范围必须在 0 到 8192 MB 之间（e2-micro 建议 1024 或 2048）。")

    zone = _checked_ssh_zone(runner, args)
    script = vps_ops.build_bootstrap_script(
        enable_bbr=enable_bbr,
        swap_mb=swap_mb,
        install_vnstat=install_vnstat,
        unattended_upgrades=unattended_upgrades,
        install_fail2ban=install_fail2ban,
        harden_ssh=harden_ssh,
    )
    ssh_args = vps_ops.format_ssh_command(args.instance, zone, script)

    modules = {
        "bbr": enable_bbr,
        "swap_mb": swap_mb,
        "vnstat": install_vnstat,
        "unattended_upgrades": unattended_upgrades,
        "fail2ban": install_fail2ban,
        "harden_ssh": harden_ssh,
    }
    if args.dry_run:
        return {
            "dry_run": True,
            "project": runner.project,
            "instance": args.instance,
            "zone": zone,
            "modules": modules,
            "remote_script": script,
            "command": _preview_cmd(runner, ssh_args),
        }

    res = runner.run(ssh_args)
    return {
        "dry_run": False,
        "project": runner.project,
        "instance": args.instance,
        "zone": zone,
        "modules": modules,
        "stdout": res.stdout,
        "stderr": res.stderr,
    }


def cmd_maintain(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    zone = _checked_ssh_zone(runner, args)
    script = vps_ops.build_maintain_script(run_upgrade=args.upgrade)
    ssh_args = vps_ops.format_ssh_command(args.instance, zone, script)
    if args.dry_run:
        return {
            "dry_run": True,
            "project": runner.project,
            "instance": args.instance,
            "zone": zone,
            "upgrade": args.upgrade,
            "remote_script": script,
            "command": _preview_cmd(runner, ssh_args),
        }
    res = runner.run(ssh_args)
    return {
        "dry_run": False,
        "project": runner.project,
        "instance": args.instance,
        "zone": zone,
        "upgrade": args.upgrade,
        "stdout": res.stdout,
        "stderr": res.stderr,
    }


def cmd_firewall_list(runner: GcloudRunner, _args: argparse.Namespace) -> dict[str, Any]:
    raw = runner.run_json(["compute", "firewall-rules", "list"]) or []
    rules = []
    for r in raw:
        rules.append(
            {
                "name": r.get("name", ""),
                "direction": r.get("direction", ""),
                "allowed": r.get("allowed") or [],
                "target_tags": r.get("targetTags") or [],
                "source_ranges": r.get("sourceRanges") or [],
                "disabled": bool(r.get("disabled")),
            }
        )
    return {"firewall_rules": rules}


def _parse_and_check_source_ranges(raw_ranges: str) -> tuple[list[str], bool]:
    """Parse CIDR source ranges via ipaddress and detect full-internet exposure,
    including non-canonical IPv6 (0:0:0:0:0:0:0:0/0) and split-default unions (0.0.0.0/1 + 128.0.0.0/1).
    """
    tokens = [r.strip() for r in (raw_ranges or "").split(",") if r.strip()]
    if not tokens:
        raise GcpVpsError(
            "必须显式指定 `--source-ranges`（例如你的公网 IP `<IP>/32`，如需全网放行请显式传 `0.0.0.0/0 --allow-public`）。"
        )
    v4_nets: list[ipaddress.IPv4Network] = []
    v6_nets: list[ipaddress.IPv6Network] = []
    normalized: list[str] = []
    for tok in tokens:
        try:
            net = ipaddress.ip_network(tok, strict=False)
        except ValueError as exc:
            raise GcpVpsError(f"非法 CIDR 来源网段 `{tok}`：{exc}") from exc
        normalized.append(str(net))
        if isinstance(net, ipaddress.IPv4Network):
            v4_nets.append(net)
        else:
            v6_nets.append(net)

    is_public = False
    if v4_nets:
        if any(n.prefixlen == 0 for n in v4_nets):
            is_public = True
        else:
            collapsed_v4 = list(ipaddress.collapse_addresses(v4_nets))
            if any(n.prefixlen == 0 for n in collapsed_v4):
                is_public = True
    if v6_nets:
        if any(n.prefixlen == 0 for n in v6_nets):
            is_public = True
        else:
            collapsed_v6 = list(ipaddress.collapse_addresses(v6_nets))
            if any(n.prefixlen == 0 for n in collapsed_v6):
                is_public = True
    return normalized, is_public


FIREWALL_DESCRIPTION = "Managed by gcp-vps-skill"


def _managed_firewall(runner: GcloudRunner, name: str) -> dict[str, Any]:
    rule = runner.run_json(["compute", "firewall-rules", "describe", name])
    if (not isinstance(rule, dict) or rule.get("name") != name or not rule.get("id")
            or rule.get("description") != FIREWALL_DESCRIPTION or rule.get("direction") != "INGRESS"
            or not rule.get("targetTags") or not rule.get("allowed") or not rule.get("network")):
        raise GcpVpsError("无法核实防火墙规则的 ID、类型或托管标记，拒绝删除。")
    return rule


def cmd_firewall_open(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    project = _resolve_active_project(runner)
    network = validate_instance_name(args.network)
    rule_name = vps_ops.validate_firewall_rule_name(args.name, GcpVpsError)
    ports = vps_ops.validate_ports_spec(args.ports, GcpVpsError)
    ranges, is_public = _parse_and_check_source_ranges(args.source_ranges)
    if is_public and not getattr(args, "allow_public", False):
        raise GcpVpsError(
            "安全护栏已拦截：来源范围覆盖全网 IPv4 或 IPv6（含 0.0.0.0/0、::/0 及其等效展开或拆分并集）。"
            "请优先限定为指定 CIDR；如确需对全网开放，请显式追加 `--allow-public`。"
        )
    source_ranges_str = ",".join(ranges)

    target_tags = [t.strip() for t in (args.tag or "").split(",") if t.strip()]
    if not target_tags:
        raise GcpVpsError("`--tag` 不能为空。")
    for tag in target_tags:
        validate_instance_name(tag)
    target_tags_str = ",".join(target_tags)
    target_tag_set = set(target_tags)

    # Fail closed if instances list cannot be queried so blast radius is never silently empty
    raw_instances = runner.run_json(["compute", "instances", "list"], check=True)
    if raw_instances is None or not isinstance(raw_instances, list):
        raise GcpVpsError("无法读取项目实例列表以评估防火墙影响范围，已安全中止。")
    affected_instances: list[str] = []
    affected_ids: list[tuple[str, str, bool]] = []
    unknown_networks: list[str] = []
    for raw_i in raw_instances:
        ni = normalize_instance(raw_i)
        if not target_tag_set.intersection(ni["tags"]):
            continue
        if ni["networks"] and network not in ni["networks"]:
            continue
        label = f"{ni['name']} ({ni['zone']})"
        if not ni["networks"]:
            unknown_networks.append(label)
        affected_instances.append(label)
        affected_ids.append((label, ni["id"], ni["managed"]))

    create_args = [
        "compute",
        "firewall-rules",
        "create",
        rule_name,
        "--direction=INGRESS",
        "--action=ALLOW",
        f"--rules={ports}",
        f"--target-tags={target_tags_str}",
        f"--source-ranges={source_ranges_str}",
        f"--network={network}",
        f"--description={FIREWALL_DESCRIPTION}",
        "--format=json",
    ]
    commands = [_preview_cmd(runner, create_args)]
    tag_args: list[str] | None = None
    zone: str | None = None
    inst_label = None
    if args.instance:
        zone = resolve_instance_zone(runner, args.instance, args.zone)
        target = _require_managed_instance(
            runner,
            args.instance,
            zone,
            allow_unmanaged=getattr(args, "allow_unmanaged", False),
            action_label="绑定防火墙网络标签（firewall open --instance）",
        )
        inst_label = f"{args.instance} ({zone})"
        if target["networks"] and network not in target["networks"]:
            raise GcpVpsError("目标实例不在指定 VPC 网络中，已中止。")
        if not target["networks"]:
            unknown_networks.append(inst_label)
        if inst_label not in affected_instances:
            affected_instances.append(inst_label)
            affected_ids.append((inst_label, target["id"], target["managed"]))
        tag_args = [
            "compute",
            "instances",
            "add-tags",
            args.instance,
            f"--zone={zone}",
            f"--tags={target_tags_str}",
        ]
        commands.append(_preview_cmd(runner, tag_args))

    shared = [
        label for label, _, managed in affected_ids
        if (inst_label and label != inst_label) or (not inst_label and not managed)
    ]
    plan_id = _plan_id(
        "open-firewall", project, rule_name, commands=commands, affected=sorted(affected_ids)
    )
    if args.dry_run:
        return {
            "dry_run": True,
            "project": runner.project,
            "rule": rule_name,
            "ports": ports,
            "tag": target_tags_str,
            "target_tags": target_tags,
            "source_ranges": ranges,
            "is_public": is_public,
            "network": network,
            "affected_instances": affected_instances,
            "shared_targets": shared,
            "unverified_networks": sorted(set(unknown_networks)),
            "plan_id": plan_id,
            "commands": commands,
        }

    if unknown_networks or any(not ident for _, ident, _ in affected_ids):
        raise GcpVpsError("无法核实受影响实例的网络或 ID，未创建防火墙规则。")
    if shared and (not args.allow_shared_tag or args.plan_id != plan_id):
        raise GcpVpsError(
            f"网络标签还会影响 {', '.join(shared)}。请改用专用标签，或核对 --dry-run 后"
            "显式传入 --allow-shared-tag --plan-id <plan_id>。"
        )
    created = runner.run_json(create_args)
    if tag_args is not None:
        try:
            runner.run(tag_args)
        except (GcpVpsError, OSError) as exc:
            # Do not delete a pre-existing or replaced rule on a failed tag operation.
            obj = created[0] if isinstance(created, list) and created else created
            created_id = obj.get("id") if isinstance(obj, dict) else None
            try:
                live = _managed_firewall(runner, rule_name)
                if not created_id or str(live["id"]) != str(created_id):
                    raise GcpVpsError("无法验证新建规则 ID")
                runner.run(["compute", "firewall-rules", "delete", rule_name, "--quiet"])
                note = "已撤销新建的防火墙规则"
            except (GcpVpsError, OSError) as rollback:
                note = f"未能撤销 {rule_name}，请立即核查规则：{rollback}"
            raise GcpVpsError(f"绑定标签失败：{exc}。{note}，请核查实例标签。") from exc
    return {
        "dry_run": False,
        "project": runner.project,
        "rule": rule_name,
        "ports": ports,
        "tag": target_tags_str,
        "target_tags": target_tags,
        "source_ranges": ranges,
        "affected_instances": affected_instances,
        "attached_instance": f"{args.instance} ({zone})" if args.instance else None,
    }


def cmd_firewall_close(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    project = _resolve_active_project(runner)
    rule_name = vps_ops.validate_firewall_rule_name(args.name, GcpVpsError)
    rule = _managed_firewall(runner, rule_name)
    rule_id = str(rule["id"])
    plan_id = _plan_id("close-firewall", project, rule_id, rule=rule)
    del_args = ["compute", "firewall-rules", "delete", rule_name, "--quiet"]
    preview_cmd = _preview_cmd(runner, del_args)
    if args.dry_run:
        return {
            "dry_run": True,
            "project": runner.project,
            "rule": rule_name,
            "rule_id": rule_id,
            "network": rule["network"],
            "target_tags": rule["targetTags"],
            "allowed": rule["allowed"],
            "source_ranges": rule.get("sourceRanges", []),
            "plan_id": plan_id,
            "command": preview_cmd,
        }
    _require_delete_plan(args, plan_id, rule_id)
    runner.run(del_args)
    return {"dry_run": False, "project": runner.project, "deleted_rule": rule_name}


def cmd_traffic(
    runner: GcloudRunner,
    args: argparse.Namespace,
    *,
    http_get: Callable[[str, dict[str, str]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if args.via_ssh:
        if not args.instance:
            raise GcpVpsError("使用 `--via-ssh` 读取机内网卡流量时必须指定 `--instance <实例名>`。")
        zone = _checked_ssh_zone(runner, args)
        remote_cmd = (
            "if command -v vnstat >/dev/null 2>&1; then "
            "echo 'MODE=vnstat'; vnstat --oneline b 2>/dev/null || true; "
            "fi; "
            "echo 'MODE=proc'; "
            "awk 'NR>2 && $1 !~ /^lo:/ {print $1, \"rx_bytes=\"$2, \"tx_bytes=\"$10}' /proc/net/dev"
        )
        ssh_args = vps_ops.format_ssh_command(args.instance, zone, remote_cmd)
        if args.dry_run:
            return {
                "dry_run": True,
                "project": runner.project,
                "source": "ssh",
                "command": _preview_cmd(runner, ssh_args),
            }
        res = runner.run(ssh_args)
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if lines and lines[0] == "MODE=vnstat" and len(lines) >= 2:
            parsed = vps_ops.parse_vnstat_oneline(lines[1])
            if parsed:
                month_tx = parsed["month"]["tx_gib"]
                pct = round((month_tx / vps_ops.STANDARD_FREE_EGRESS_GIB) * 100.0, 1)
                return {
                    "source": "vnstat-ssh",
                    "instance": args.instance,
                    "zone": zone,
                    "vnstat": parsed,
                    "month_egress_gib": month_tx,
                    "standard_free_limit_gib": vps_ops.STANDARD_FREE_EGRESS_GIB,
                    "free_quota_used_pct": pct,
                    "status": "CRITICAL" if pct >= 90 else ("WARN" if pct >= 70 else "OK"),
                }
        proc_stats = vps_ops.parse_proc_net_dev(res.stdout)
        return {
            "source": "proc-net-dev-ssh",
            "instance": args.instance,
            "zone": zone,
            "interfaces_since_boot": proc_stats,
            "note": "机内未安装 vnstat，当前仅显示本次开机以来的网卡累计字节。建议运行 `bootstrap --vnstat` 开启按月持久化统计。",
        }

    project = _resolve_active_project(runner)
    start_iso, end_iso = vps_ops.compute_time_window(days=args.days)
    if args.dry_run:
        return {
            "dry_run": True,
            "source": "cloud-monitoring",
            "project": project,
            "instance": args.instance,
            "interval": {"start": start_iso, "end": end_iso},
            "metrics": [
                "compute.googleapis.com/instance/network/sent_bytes_count",
                "compute.googleapis.com/instance/network/received_bytes_count",
            ],
        }

    token_res = runner.run(["auth", "print-access-token"], include_project=False)
    token = token_res.stdout.strip()
    if not token:
        raise GcpVpsError("无法获取 gcloud access token，请先运行 `gcloud auth login`。")

    sent = vps_ops.query_monitoring_series(
        project,
        token,
        "compute.googleapis.com/instance/network/sent_bytes_count",
        start_iso,
        end_iso,
        instance_name=args.instance,
        http_get=http_get,
        error_cls=GcpVpsError,
    )
    received = vps_ops.query_monitoring_series(
        project,
        token,
        "compute.googleapis.com/instance/network/received_bytes_count",
        start_iso,
        end_iso,
        instance_name=args.instance,
        http_get=http_get,
        error_cls=GcpVpsError,
    )
    summary = vps_ops.summarize_monitoring_timeseries(sent, received)
    summary["source"] = "cloud-monitoring"
    summary["project"] = project
    summary["interval"] = {"start": start_iso, "end": end_iso}
    return summary


def cmd_client_detect(_runner: GcloudRunner, _args: argparse.Namespace) -> dict[str, Any]:
    return client_tools.detect_local_clients()


def cmd_client_install(_runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    if args.client not in client_tools.CLIENT_MAP:
        raise GcpVpsError(
            f"不支持的客户端 `{args.client}`，可选: {', '.join(client_tools.CLIENT_MAP)}"
        )

    detection = client_tools.detect_local_clients()
    if detection["has_existing_client"] and not args.force:
        names = ", ".join(d["name"] for d in detection["detected"])
        reason = (
            f"已存在同类客户端（{names}）"
            if names
            else f"已启用本地代理（{detection.get('active_local_proxy')}）"
        )
        return {
            "installed": False,
            "skipped_existing": True,
            "active_local_proxy": detection.get("active_local_proxy"),
            "detected": detection["detected"],
            "message": f"检测到本机{reason}，已跳过下载避免重复安装。如仍需额外安装开源客户端，请显式追加 `--force`。",
        }

    spec = client_tools.CLIENT_MAP[args.client]
    install_cmd = client_tools.get_install_command(args.client)
    if not install_cmd:
        return {
            "installed": False,
            "manual_download_required": True,
            "client": spec.name,
            "github_releases": spec.github_releases,
            "message": f"当前系统暂无 `{spec.name}` 的自动包管理器命令，请前往官方 Releases 下载：{spec.github_releases}",
        }

    if args.dry_run or not args.yes:
        return {
            "dry_run": True,
            "client": spec.name,
            "github_releases": spec.github_releases,
            "command": install_cmd,
            "note": "确认下载并安装请追加 `--yes`（去掉 `--dry-run`）。",
        }

    try:
        completed = subprocess.run(
            install_cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GcpVpsError(
            f"安装 {spec.name} 超时（>600s），可改用官方 Releases 手动下载：{spec.github_releases}"
        ) from exc
    if completed.returncode != 0:
        raise GcpVpsError(
            f"安装 {spec.name} 失败 (exit {completed.returncode})：{(completed.stderr or completed.stdout).strip()}\n"
            f"可改用官方 Releases 手动下载：{spec.github_releases}"
        )
    return {
        "dry_run": False,
        "installed": True,
        "client": spec.name,
        "command": install_cmd,
        "stdout": completed.stdout[-500:],
    }


def cmd_client_export_profile(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    server = args.server
    bypass_ip = args.bypass_ip
    zone: str | None = None
    live_ip: str | None = None

    if server:
        try:
            server = client_tools.validate_server_host(server)
        except ValueError as exc:
            raise GcpVpsError(str(exc)) from exc
    if bypass_ip:
        try:
            bypass_ip = client_tools.validate_server_host(bypass_ip)
        except ValueError as exc:
            raise GcpVpsError(f"`--bypass-ip` 非法：{exc}") from exc

    if args.instance and (not server or (not bypass_ip and server.strip().lower() in {"127.0.0.1", "localhost", "::1"})):
        zone = resolve_instance_zone(runner, args.instance, args.zone)
        described = runner.run_json(
            ["compute", "instances", "describe", args.instance, f"--zone={zone}"]
        )
        norm = normalize_instance(described) if isinstance(described, dict) else {}
        live_ip = norm.get("external_ip")

    if not server:
        if not args.instance:
            raise GcpVpsError("请传入 `--instance <实例名>` 自动获取公网 IP，或直接传入 `--server <IP/域名>`。")
        if not live_ip:
            raise GcpVpsError(f"实例 `{args.instance}` 当前未分配外部公网 IP（可能处于关机状态）。")
        server = live_ip
    elif server.strip().lower() in {"127.0.0.1", "localhost", "::1"} and not bypass_ip and live_ip:
        bypass_ip = live_ip

    proxy_name = args.proxy_name or (args.instance or "gcp-vps")
    if any(ch in proxy_name for ch in ("\r", "\n")):
        raise GcpVpsError("`--proxy-name` 不能包含换行符。")
    show_secrets = getattr(args, "show_secrets", False)
    yaml_for_file = client_tools.generate_clash_profile_template(
        proxy_name=proxy_name,
        server=server,
        port=args.port,
        proxy_type=args.type,
        username=args.username,
        password=args.password,
        cipher=args.cipher,
        uuid=args.uuid,
        sni=args.sni,
        flow=args.flow,
        public_key=args.public_key,
        short_id=args.short_id,
        fingerprint=args.fingerprint,
        insecure=args.insecure,
        bypass_ip=bypass_ip,
    )
    yaml_for_preview = client_tools.generate_clash_profile_template(
        proxy_name=proxy_name,
        server=server,
        port=args.port,
        proxy_type=args.type,
        username="<REDACTED>" if (args.username and not show_secrets) else args.username,
        password="<REDACTED>" if (args.password and not show_secrets) else args.password,
        cipher=args.cipher,
        uuid="<REDACTED>" if (args.uuid and not show_secrets) else args.uuid,
        sni=args.sni,
        flow=args.flow,
        public_key=args.public_key,
        short_id=args.short_id,
        fingerprint=args.fingerprint,
        insecure=args.insecure,
        bypass_ip=bypass_ip,
    )
    transition_note = (
        "当前指向本机回环隧道（适合临时验证）：从旧代理切到新配置会经历「旧代理→真实流量→VPS」瞬断，"
        "已自动保留直连防自环规则；日常长期使用推荐客户端直连 VPS 公网端口。"
        if server.strip().lower() in {"127.0.0.1", "localhost", "::1"}
        else "直连 VPS 模式：切换节点时由客户端内核通过真实流量直接拨号至 VPS，免本地常驻隧道且天然免疫 TUN 自环。"
    )
    if args.output and not args.dry_run:
        out_path = pathlib.Path(args.output)
        try:
            client_tools.write_private_text(out_path, yaml_for_file)
        except (ValueError, OSError) as exc:
            raise GcpVpsError(str(exc)) from exc
        return {
            "written": True,
            "output_path": str(out_path.resolve()),
            "server": server,
            "bypass_ip": bypass_ip,
            "proxy_name": proxy_name,
            "type": args.type,
            "port": args.port,
            "secrets_redacted_in_output": True,
            "note": transition_note,
        }
    return {
        "written": False,
        "dry_run": args.dry_run,
        "server": server,
        "bypass_ip": bypass_ip,
        "proxy_name": proxy_name,
        "type": args.type,
        "port": args.port,
        "secrets_redacted": not show_secrets,
        "note": transition_note + "（预览默认对密码/UUID 脱敏，建议导出为空模板后在本地安全填入凭据。）",
        "yaml": yaml_for_preview,
    }


def cmd_client_update_ip(runner: GcloudRunner, args: argparse.Namespace) -> dict[str, Any]:
    profile_path = pathlib.Path(args.profile)
    if not profile_path.is_file():
        raise GcpVpsError(f"配置文件不存在：{profile_path}")

    new_ip = args.server
    if new_ip:
        try:
            new_ip = client_tools.validate_server_host(new_ip)
        except ValueError as exc:
            raise GcpVpsError(str(exc)) from exc
    zone: str | None = None
    if not new_ip:
        if not args.instance:
            raise GcpVpsError("请指定 `--instance <实例名>`（或手动传 `--server <新IP>`）。")
        zone = resolve_instance_zone(runner, args.instance, args.zone)
        described = runner.run_json(
            ["compute", "instances", "describe", args.instance, f"--zone={zone}"]
        )
        norm = normalize_instance(described) if isinstance(described, dict) else {}
        new_ip = norm.get("external_ip")
        if not new_ip:
            raise GcpVpsError(f"实例 `{args.instance}` 当前没有外部公网 IP（请先开机）。")

    original = profile_path.read_text(encoding="utf-8")
    try:
        updated, count = client_tools.update_yaml_server_ip(
            original,
            new_ip,
            proxy_name=args.proxy_name,
            allow_multiple=getattr(args, "allow_multiple", False),
        )
    except ValueError as exc:
        raise GcpVpsError(str(exc)) from exc
    if count == 0:
        raise GcpVpsError(
            f"未在 `{profile_path}` 中找到匹配的 `server:` 字段"
            + (f"（proxy_name=`{args.proxy_name}`）" if args.proxy_name else "")
            + "。"
        )

    if args.dry_run:
        return {
            "dry_run": True,
            "profile": str(profile_path),
            "new_ip": new_ip,
            "matched_entries": count,
        }

    backup_path = profile_path.with_suffix(profile_path.suffix + ".bak")
    try:
        client_tools.write_private_text(backup_path, original)
        client_tools.write_private_text(profile_path, updated)
    except (ValueError, OSError) as exc:
        raise GcpVpsError(str(exc)) from exc
    return {
        "dry_run": False,
        "profile": str(profile_path),
        "backup": str(backup_path),
        "new_ip": new_ip,
        "updated_entries": count,
    }


def print_human(command: str, data: dict[str, Any]) -> None:
    if command in {"doctor", "preflight"}:
        label = "Preflight 资格检查" if command == "preflight" else "Doctor 状态"
        print(f"{label}: {'PASS' if data['ok'] else 'NEEDS_ACTION'}")
        for c in data["checks"]:
            print(f"  [{c['status']}] {c['name']}: {c['detail']}")
            if c.get("fix"):
                print(f"        -> 处理建议: {c['fix']}")
        for r in data.get("user_reminders") or []:
            print(f"  [提示] {r}")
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
        if not data.get("pricing_known", True):
            print(
                f"月成本估算 ({data['region']} | {data['machine_type']} | "
                f"{data['disk_gb']}GiB {data['disk_type']} | {data['network_tier']}): [无法估价]"
            )
            for w in data["warnings"]:
                print(f"  [!] {w}")
            return
        b = data["breakdown_usd"]
        if data["within_credit"] is True:
            status = "在赠金内"
        elif data["within_credit"] is False:
            status = "超出赠金"
        else:
            status = "赠金抵扣资格未知"
        print(
            f"月成本估算 [参考价 {data.get('pricing_as_of', PRICING_AS_OF)}] "
            f"({data['region']} | {data['machine_type']}"
            f"{' SPOT' if data['spot'] else ''} | {data['hours_per_day']}h/天 ≈ {data['monthly_hours']}h/月 | "
            f"{data['disk_gb']}GiB {data['disk_type']} | {data['network_tier']}):"
        )
        print(
            f"  算力: ${b['compute']:.2f} | 外部IPv4: ${b['external_ipv4']:.2f} | "
            f"硬盘: ${b['disk']:.2f} | 流量({data['egress_gb']}GiB): ${b['egress']:.2f}"
        )
        rem = data.get("remaining_credit_usd")
        rem_str = f"${rem:.2f}" if rem is not None else "N/A(通常不在赠金范围)"
        print(
            f"  合计: ${data['total_usd']:.2f}/月 | 赠金: ${data['credit_usd']:.2f} | "
            f"结余: {rem_str} [{status}]"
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

    if command == "traffic" and data.get("source") == "cloud-monitoring" and not data.get("dry_run"):
        iv = data.get("interval") or {}
        print(
            f"出站流量统计 [{data['status']}] ({iv.get('start', '?')} ~ {iv.get('end', '?')}):"
        )
        print(
            f"  合计出站: {data['total_egress_gib']:.3f} GiB / {data['standard_free_limit_gib']:.0f} GiB "
            f"({data['free_quota_used_pct']:.1f}%) | 剩余免费额度约 {data['remaining_free_gib']:.3f} GiB | "
            f"入站(免费): {data['total_ingress_gib']:.3f} GiB"
        )
        for inst in data.get("instances") or []:
            print(
                f"  - {inst['instance_name']} ({inst['zone']}): "
                f"出站 {inst['egress_gib']:.3f} GiB | 入站 {inst['ingress_gib']:.3f} GiB"
            )
        if data.get("note"):
            print(f"  [注] {data['note']}")
        return

    if command == "client" and "has_existing_client" in data:
        print(f"本地客户端检测 ({data['os']}):")
        if data["detected"]:
            for d in data["detected"]:
                st = "运行中" if d["running"] else "已安装"
                p_hint = d["paths"][0] if d["paths"] else "-"
                print(f"  - {d['name']} [{st}] ({d['family']}) | {p_hint}")
        else:
            print("  (未匹配到常见开源代理客户端安装路径)")
        if data.get("active_local_proxy"):
            print(f"  [活跃本地代理] {data['active_local_proxy']}")
        print(f"  建议: {data['advice']}")
        return

    print(json.dumps(data, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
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
        allow_abbrev=False,
    )
    parser.add_argument("--project", default=None, help="Override active gcloud project ID")
    parser.add_argument("--json", action="store_true", default=False, help="Output structured JSON")

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "doctor",
        parents=[common],
        allow_abbrev=False,
        help="Check network, gcloud CLI, login, project, billing, and Compute API",
    )
    p_pre = subparsers.add_parser(
        "preflight",
        parents=[common],
        allow_abbrev=False,
        help="Full pre-flight eligibility check (network, billing, regional quota, schedule IAM, local client)",
    )
    p_pre.add_argument("--region", help="Also verify CPUS & IN_USE_ADDRESSES quota in this target region")
    p_pre.add_argument(
        "--for-schedule",
        action="store_true",
        help="Require Compute Engine Service Agent IAM binding (fail if missing or unknown)",
    )
    p_pre.add_argument(
        "--skip-client-detect",
        action="store_true",
        help="Skip scanning local processes/registry for proxy clients",
    )
    p_proj = subparsers.add_parser(
        "projects",
        parents=[common],
        allow_abbrev=False,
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
        allow_abbrev=False,
        help="Set the default active gcloud project",
    )
    p_setp.add_argument("project_id", help="Target GCP project ID")
    p_setp.add_argument("--dry-run", action="store_true")

    p_en = subparsers.add_parser(
        "enable-api",
        parents=[common],
        allow_abbrev=False,
        help="Enable Compute Engine API (compute.googleapis.com) on the active project",
    )
    p_en.add_argument("--dry-run", action="store_true")

    subparsers.add_parser(
        "presets",
        parents=[common],
        allow_abbrev=False,
        help="List recommended GCP regions and credit tiers",
    )

    p_est = subparsers.add_parser(
        "estimate",
        parents=[common],
        allow_abbrev=False,
        help="Estimate monthly VPS spend against credit tier",
    )
    p_est.add_argument("--region", default="asia-east1")
    p_est.add_argument("--machine-type", default="e2-micro")
    p_est.add_argument("--hours-per-day", type=float, default=16.0)
    p_est.add_argument("--disk-gb", type=int, default=10)
    p_est.add_argument("--disk-type", default="pd-standard")
    p_est.add_argument("--spot", action="store_true")
    p_est.add_argument("--network-tier", default="STANDARD", choices=["STANDARD", "PREMIUM"])
    p_est.add_argument("--egress-gb", type=float, default=50.0)
    p_est.add_argument("--credit", type=float, default=10.0)
    p_est.add_argument("--non-china-egress", action="store_true")

    p_create = subparsers.add_parser(
        "create",
        parents=[common],
        allow_abbrev=False,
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
    p_create.add_argument(
        "--attach-default-sa",
        action="store_true",
        help="Attach default Compute Engine service account (disabled by default for least privilege)",
    )
    p_create.add_argument("--accept-unknown-price", action="store_true", help="Approve an unpriced machine after manual review")
    p_create.add_argument("--dry-run", action="store_true", help="Preview gcloud command without executing")

    p_list = subparsers.add_parser("list", parents=[common], allow_abbrev=False, help="List Compute Engine instances")
    p_list.add_argument("--managed-only", action="store_true", help="Show only gcp-vps-skill managed VMs")

    for act in ("start", "stop", "delete"):
        p_act = subparsers.add_parser(act, parents=[common], allow_abbrev=False, help=f"{act.capitalize()} a VM instance")
        p_act.add_argument("instance", help="VM instance name")
        p_act.add_argument("--zone", help="VM zone (auto-resolved if omitted)")
        p_act.add_argument(
            "--allow-unmanaged",
            action="store_true",
            help=f"Allow {act} on a VM without managed-by=gcp-vps-skill label",
        )
        if act == "delete":
            p_act.add_argument("--confirm-delete", action="store_true", help="Required confirmation to delete VM")
            p_act.add_argument("--plan-id", help="Matching plan_id returned by delete --dry-run")
            p_act.add_argument("--keep-boot-disk", action="store_true", help="Keep boot disk after deleting VM (extra data disks may still auto-delete)")
            p_act.add_argument("--keep-all-disks", action="store_true", help="Keep ALL attached boot and data disks after deleting VM")
        p_act.add_argument("--dry-run", action="store_true")

    p_sw = subparsers.add_parser(
        "switch-region",
        parents=[common],
        allow_abbrev=False,
        help="Stop other running managed VMs and start (or create) one in target region",
    )
    p_sw.add_argument("--target-region", required=True)
    p_sw.add_argument("--target-zone")
    p_sw.add_argument("--target-name")
    p_sw.add_argument("--create-if-missing", action="store_true")
    p_sw.add_argument("--stop-all-running", action="store_true", help="Also stop unmanaged running VMs (never detaches unmanaged policies)")
    p_sw.add_argument("--allow-unmanaged-target", action="store_true", help="Allow targeting an unmanaged VM by --target-name")
    p_sw.add_argument("--keep-old-schedules", action="store_true", help="Do not detach schedules from other managed VMs")
    p_sw.add_argument("--machine-type", default="e2-micro")
    p_sw.add_argument("--disk-gb", type=int, default=10)
    p_sw.add_argument("--image-family", default="debian-12")
    p_sw.add_argument("--image-project", default="debian-cloud")
    p_sw.add_argument("--spot", action="store_true")
    p_sw.add_argument("--schedule")
    p_sw.add_argument("--accept-unknown-price", action="store_true", help="Approve an unpriced new VM after manual review")
    p_sw.add_argument("--dry-run", action="store_true")

    p_sched = subparsers.add_parser(
        "schedule",
        parents=[common],
        allow_abbrev=False,
        help="Manage native Compute Engine Instance Schedules",
    )
    sched_sub = p_sched.add_subparsers(dest="schedule_action", required=True)

    sched_sub.add_parser("list", parents=[common], allow_abbrev=False, help="List Instance Schedule resource policies")

    p_sc = sched_sub.add_parser(
        "create",
        parents=[common],
        allow_abbrev=False,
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
            allow_abbrev=False,
            help=f"{bind_act.capitalize()} schedule to a VM",
        )
        p_sb.add_argument("--policy", required=True)
        p_sb.add_argument("--instance", required=True)
        p_sb.add_argument("--zone")
        p_sb.add_argument("--allow-unmanaged", action="store_true", help="Allow modifying schedule on an unmanaged VM")
        p_sb.add_argument("--dry-run", action="store_true")

    p_sd = sched_sub.add_parser(
        "delete",
        parents=[common],
        allow_abbrev=False,
        help="Delete a regional Instance Schedule policy",
    )
    p_sd.add_argument("--name", required=True)
    p_sd.add_argument("--region", required=True)
    p_sd.add_argument("--confirm-delete", action="store_true", help="Required confirmation to delete schedule")
    p_sd.add_argument("--plan-id", help="Matching plan_id from schedule delete --dry-run")
    p_sd.add_argument("--dry-run", action="store_true")

    p_sg = sched_sub.add_parser(
        "grant-iam",
        parents=[common],
        allow_abbrev=False,
        help="Preview (or with --apply, grant) required start/stop IAM role to Compute Engine Service Agent",
    )
    p_sg.add_argument("--apply", action="store_true", help="Actually execute project IAM binding (default is preview only)")
    p_sg.add_argument("--dry-run", action="store_true")

    subparsers.add_parser(
        "audit",
        parents=[common],
        allow_abbrev=False,
        help="Audit GCP project for cost leaks and billing traps",
    )

    p_ssh = subparsers.add_parser(
        "ssh",
        parents=[common],
        allow_abbrev=False,
        help="Run a remote command over gcloud SSH or print interactive SSH command",
    )
    p_ssh.add_argument("instance", help="VM instance name")
    p_ssh.add_argument("--zone", help="VM zone (auto-resolved if omitted)")
    p_ssh.add_argument(
        "--command",
        dest="remote_command",
        help="Remote command to run (omit to print interactive command)",
    )
    p_ssh.add_argument("--allow-unmanaged", action="store_true", help="Explicitly allow SSH to this unmanaged VM")
    p_ssh.add_argument("--dry-run", action="store_true")

    p_boot = subparsers.add_parser(
        "bootstrap",
        parents=[common],
        allow_abbrev=False,
        help="Post-provisioning modular VM setup (BBR, Swap, vnstat, security hardening)",
    )
    p_boot.add_argument("instance", help="VM instance name")
    p_boot.add_argument("--zone", help="VM zone (auto-resolved if omitted)")
    p_boot.add_argument("--allow-unmanaged", action="store_true", help="Allow bootstrapping an unmanaged VM")
    p_boot.add_argument(
        "--preset",
        choices=["basic"],
        help="basic = --bbr --swap 1024 --vnstat --unattended-upgrades",
    )
    p_boot.add_argument("--bbr", action="store_true", help="Enable Linux TCP BBR + fq qdisc")
    p_boot.add_argument("--swap", type=int, default=0, help="Create swapfile in MB (e.g. 1024 for e2-micro)")
    p_boot.add_argument("--vnstat", action="store_true", help="Install & enable vnstat traffic tracker")
    p_boot.add_argument("--unattended-upgrades", action="store_true", help="Enable automatic security updates")
    p_boot.add_argument("--fail2ban", action="store_true", help="Install & enable fail2ban for SSH")
    p_boot.add_argument("--harden-ssh", action="store_true", help="Disable SSH password auth (keep keys)")
    p_boot.add_argument("--dry-run", action="store_true")

    p_maint = subparsers.add_parser(
        "maintain",
        parents=[common],
        allow_abbrev=False,
        help="Inspect remote VM health, memory/swap, disk, BBR, traffic, and optional apt upgrade",
    )
    p_maint.add_argument("instance", help="VM instance name")
    p_maint.add_argument("--zone", help="VM zone (auto-resolved if omitted)")
    p_maint.add_argument("--upgrade", action="store_true", help="Also run apt-get upgrade & autoremove")
    p_maint.add_argument("--allow-unmanaged", action="store_true", help="Allow SSH checks or upgrades on an unmanaged VM")
    p_maint.add_argument("--dry-run", action="store_true")

    p_fw = subparsers.add_parser(
        "firewall",
        parents=[common],
        allow_abbrev=False,
        help="Manage tag-scoped VPC firewall rules",
    )
    fw_sub = p_fw.add_subparsers(dest="firewall_action", required=True)
    fw_sub.add_parser("list", parents=[common], allow_abbrev=False, help="List VPC firewall rules")
    p_fwo = fw_sub.add_parser("open", parents=[common], allow_abbrev=False, help="Open specific ports for a network tag")
    p_fwo.add_argument("--name", required=True, help="Firewall rule name")
    p_fwo.add_argument("--ports", required=True, help="Port spec, e.g. tcp:443 or tcp:443,udp:443")
    p_fwo.add_argument("--tag", required=True, help="Target network tag (or comma-separated tags)")
    p_fwo.add_argument("--source-ranges", required=True, help="Allowed CIDR list (e.g. 203.0.113.5/32, or 0.0.0.0/0 with --allow-public)")
    p_fwo.add_argument("--allow-public", action="store_true", help="Explicit confirmation required for full-internet IPv4/IPv6 ranges")
    p_fwo.add_argument("--instance", help="Optionally attach --tag to this VM instance")
    p_fwo.add_argument("--zone", help="VM zone when --instance is provided")
    p_fwo.add_argument("--allow-unmanaged", action="store_true", help="Allow attaching --tag to an unmanaged VM")
    p_fwo.add_argument("--network", default="default", help="VPC network in this project")
    p_fwo.add_argument("--allow-shared-tag", action="store_true", help="Authorize additional targets shown in the preview")
    p_fwo.add_argument("--plan-id", help="Matching plan_id for shared-tag approval")
    p_fwo.add_argument("--dry-run", action="store_true")
    p_fwc = fw_sub.add_parser("close", parents=[common], allow_abbrev=False, help="Delete a VPC firewall rule")
    p_fwc.add_argument("--name", required=True, help="Firewall rule name")
    p_fwc.add_argument("--confirm-delete", action="store_true", help="Required confirmation to delete firewall rule")
    p_fwc.add_argument("--plan-id", help="Matching plan_id from firewall close --dry-run")
    p_fwc.add_argument("--dry-run", action="store_true")

    p_tr = subparsers.add_parser(
        "traffic",
        parents=[common],
        allow_abbrev=False,
        help="Check monthly/recent VM egress traffic against the 200 GiB Standard Tier free quota",
    )
    p_tr.add_argument("--instance", help="Filter by VM instance name (required for --via-ssh)")
    p_tr.add_argument("--zone", help="VM zone (for --via-ssh)")
    p_tr.add_argument("--days", type=int, help="Lookback N days instead of month-to-date (Cloud Monitoring)")
    p_tr.add_argument("--via-ssh", action="store_true", help="Read on-box vnstat / /proc/net/dev via SSH")
    p_tr.add_argument("--allow-unmanaged", action="store_true", help="Allow --via-ssh on an unmanaged VM")
    p_tr.add_argument("--dry-run", action="store_true")

    p_cli = subparsers.add_parser(
        "client",
        parents=[common],
        allow_abbrev=False,
        help="Detect local open-source clients (Clash Verge Rev etc.), guide install, and sync ephemeral IP",
    )
    cli_sub = p_cli.add_subparsers(dest="client_action", required=True)
    cli_sub.add_parser("detect", parents=[common], allow_abbrev=False, help="Scan local machine for existing proxy clients")

    p_ci = cli_sub.add_parser(
        "install",
        parents=[common],
        allow_abbrev=False,
        help="Guide or install an open-source client (checks existing clients first)",
    )
    p_ci.add_argument("--client", default="clash-verge-rev", choices=list(client_tools.CLIENT_MAP))
    p_ci.add_argument("--force", action="store_true", help="Allow installing even if another client exists")
    p_ci.add_argument("--yes", action="store_true", help="Actually run package manager install")
    p_ci.add_argument("--dry-run", action="store_true")

    p_ce = cli_sub.add_parser(
        "export-profile",
        parents=[common],
        allow_abbrev=False,
        help="Generate a standalone Clash Verge / Mihomo YAML profile template for your VPS",
    )
    p_ce.add_argument("--instance", help="VM name to auto-fetch current external IP")
    p_ce.add_argument("--zone", help="VM zone")
    p_ce.add_argument("--server", help="Manual server IP/domain override")
    p_ce.add_argument("--proxy-name", help="Node display name in YAML")
    p_ce.add_argument("--type", default="socks5", help="Protocol type (e.g. socks5, http, ss, trojan, vless, hysteria2)")
    p_ce.add_argument("--port", type=int, default=1080)
    p_ce.add_argument("--username")
    p_ce.add_argument("--password")
    p_ce.add_argument("--cipher")
    p_ce.add_argument("--uuid")
    p_ce.add_argument("--sni")
    p_ce.add_argument("--flow", help="VLESS flow, e.g. xtls-rprx-vision")
    p_ce.add_argument("--public-key", help="VLESS Reality public key")
    p_ce.add_argument("--short-id", help="VLESS Reality short-id")
    p_ce.add_argument("--fingerprint", help="uTLS client-fingerprint, e.g. chrome")
    p_ce.add_argument("--insecure", action="store_true", help="Set skip-cert-verify: true (for self-signed certs)")
    p_ce.add_argument(
        "--bypass-ip",
        help="Add top `IP-CIDR,<ip>/32,DIRECT,no-resolve` rule (auto-resolved when --server 127.0.0.1 + --instance)",
    )
    p_ce.add_argument("--output", help="Write YAML template to this file path (owner-only permissions)")
    p_ce.add_argument("--show-secrets", action="store_true", help="Include raw password/UUID in dry-run preview (redacted by default)")
    p_ce.add_argument("--dry-run", action="store_true")

    p_cu = cli_sub.add_parser(
        "update-ip",
        parents=[common],
        allow_abbrev=False,
        help="Sync a VM's latest ephemeral external IP into a local Clash/Mihomo YAML profile (creates .bak)",
    )
    p_cu.add_argument("--profile", required=True, help="Path to local YAML profile file")
    p_cu.add_argument("--instance", help="VM instance name to read live external IP")
    p_cu.add_argument("--zone", help="VM zone")
    p_cu.add_argument("--server", help="Manual new IP/host override")
    p_cu.add_argument("--proxy-name", help="Only update the node matching this proxy name (required for multi-node YAML)")
    p_cu.add_argument("--allow-multiple", action="store_true", help="Allow updating multiple server entries when --proxy-name is omitted")
    p_cu.add_argument("--dry-run", action="store_true")

    return parser


def dispatch(args: argparse.Namespace, runner: GcloudRunner) -> dict[str, Any]:
    cmd = args.command
    if cmd == "doctor":
        return cmd_doctor(runner, args)
    if cmd == "preflight":
        return cmd_preflight(runner, args)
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
    if cmd == "ssh":
        return cmd_ssh(runner, args)
    if cmd == "bootstrap":
        return cmd_bootstrap(runner, args)
    if cmd == "maintain":
        return cmd_maintain(runner, args)
    if cmd == "firewall":
        fa = args.firewall_action
        if fa == "list":
            return cmd_firewall_list(runner, args)
        if fa == "open":
            return cmd_firewall_open(runner, args)
        if fa == "close":
            return cmd_firewall_close(runner, args)
    if cmd == "traffic":
        return cmd_traffic(runner, args)
    if cmd == "client":
        ca = args.client_action
        if ca == "detect":
            return cmd_client_detect(runner, args)
        if ca == "install":
            return cmd_client_install(runner, args)
        if ca == "export-profile":
            return cmd_client_export_profile(runner, args)
        if ca == "update-ip":
            return cmd_client_update_ip(runner, args)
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
    if args.command in {"doctor", "preflight"} and result.get("ok") is False:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
