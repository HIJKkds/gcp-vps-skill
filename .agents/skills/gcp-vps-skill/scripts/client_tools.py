"""Local open-source proxy/network client detection, install guidance, and
Clash Verge Rev / Mihomo profile template & ephemeral IP sync utilities.

Safety & UX principles:
- ALWAYS detect whether the user already has a compatible client installed/running
  BEFORE prompting or attempting to download/install a new one.
- NEVER modify global OS proxy settings or overwrite existing user profiles without backup.
"""

from __future__ import annotations

import dataclasses
import os
import pathlib
import platform
import re
import shutil
import subprocess
from typing import Any


@dataclasses.dataclass(frozen=True)
class ClientSpec:
    id: str
    name: str
    family: str  # mihomo/clash | sing-box | v2ray
    binaries: tuple[str, ...]
    process_names: tuple[str, ...]
    windows_paths: tuple[str, ...]
    macos_apps: tuple[str, ...]
    linux_paths: tuple[str, ...]
    github_releases: str
    winget_id: str | None = None
    brew_cask: str | None = None


KNOWN_CLIENTS: tuple[ClientSpec, ...] = (
    ClientSpec(
        id="clash-verge-rev",
        name="Clash Verge Rev",
        family="mihomo/clash",
        binaries=("clash-verge", "clash-verge.exe"),
        process_names=("clash-verge.exe", "clash-verge", "verge-mihomo.exe", "verge-mihomo-alpha.exe"),
        windows_paths=(
            r"%ProgramFiles%\Clash Verge\clash-verge.exe",
            r"%LOCALAPPDATA%\Programs\Clash Verge\clash-verge.exe",
            r"%LOCALAPPDATA%\Clash Verge\clash-verge.exe",
        ),
        macos_apps=("Clash Verge.app",),
        linux_paths=("/usr/bin/clash-verge", "/usr/local/bin/clash-verge"),
        github_releases="https://github.com/clash-verge-rev/clash-verge-rev/releases",
        winget_id="ClashVergeRev.ClashVergeRev",
        brew_cask="clash-verge-rev",
    ),
    ClientSpec(
        id="nodex",
        name="Nodex",
        family="mihomo/clash",
        binaries=("nodex", "nodex.exe"),
        process_names=("nodex.exe", "nodex-corehost.exe"),
        windows_paths=(
            r"%ProgramFiles%\Nodex\nodex.exe",
            r"%LOCALAPPDATA%\Programs\Nodex\nodex.exe",
        ),
        macos_apps=("Nodex.app",),
        linux_paths=(),
        github_releases="https://github.com/clash-verge-rev/clash-verge-rev/releases",
    ),
    ClientSpec(
        id="clash-for-windows",
        name="Clash for Windows",
        family="clash",
        binaries=("Clash for Windows.exe",),
        process_names=("clash for windows.exe", "clash-win64.exe"),
        windows_paths=(
            r"%ProgramFiles%\Clash for Windows\Clash for Windows.exe",
            r"%LOCALAPPDATA%\Programs\Clash for Windows\Clash for Windows.exe",
        ),
        macos_apps=("Clash for Windows.app",),
        linux_paths=(),
        github_releases="https://github.com/clash-verge-rev/clash-verge-rev/releases",
    ),
    ClientSpec(
        id="mihomo-party",
        name="Clash Party / Mihomo Party",
        family="mihomo/clash",
        binaries=("mihomo-party", "clash-party", "Mihomo Party.exe", "Clash Party.exe"),
        process_names=("mihomo-party.exe", "clash-party.exe", "Mihomo Party.exe", "Clash Party.exe"),
        windows_paths=(
            r"%ProgramFiles%\Mihomo Party\Mihomo Party.exe",
            r"%LOCALAPPDATA%\Programs\mihomo-party\Mihomo Party.exe",
            r"%ProgramFiles%\Clash Party\Clash Party.exe",
            r"%LOCALAPPDATA%\Programs\clash-party\Clash Party.exe",
        ),
        macos_apps=("Mihomo Party.app", "Clash Party.app"),
        linux_paths=("/opt/mihomo-party/mihomo-party", "/opt/clash-party/clash-party"),
        github_releases="https://github.com/mihomo-party-org/clash-party/releases",
    ),
    ClientSpec(
        id="flclash",
        name="FlClash",
        family="mihomo/clash",
        binaries=("FlClash", "FlClash.exe"),
        process_names=("FlClash.exe", "FlClash"),
        windows_paths=(
            r"%ProgramFiles%\FlClash\FlClash.exe",
            r"%LOCALAPPDATA%\Programs\FlClash\FlClash.exe",
        ),
        macos_apps=("FlClash.app",),
        linux_paths=("/usr/bin/flclash",),
        github_releases="https://github.com/chen08209/FlClash/releases",
    ),
    ClientSpec(
        id="clash-nyanpasu",
        name="Clash Nyanpasu",
        family="mihomo/clash",
        binaries=("clash-nyanpasu", "clash-nyanpasu.exe"),
        process_names=("clash-nyanpasu.exe", "clash-nyanpasu"),
        windows_paths=(
            r"%ProgramFiles%\Clash Nyanpasu\clash-nyanpasu.exe",
            r"%LOCALAPPDATA%\Programs\Clash Nyanpasu\clash-nyanpasu.exe",
        ),
        macos_apps=("Clash Nyanpasu.app",),
        linux_paths=("/usr/bin/clash-nyanpasu",),
        github_releases="https://github.com/libnyanpasu/clash-nyanpasu/releases",
    ),
    ClientSpec(
        id="v2rayn",
        name="v2rayN",
        family="v2ray/sing-box",
        binaries=("v2rayN", "v2rayN.exe"),
        process_names=("v2rayN.exe", "v2rayN"),
        windows_paths=(
            r"%LOCALAPPDATA%\Programs\v2rayN\v2rayN.exe",
            r"%ProgramFiles%\v2rayN\v2rayN.exe",
        ),
        macos_apps=("v2rayN.app",),
        linux_paths=("/usr/bin/v2rayN",),
        github_releases="https://github.com/2dust/v2rayN/releases",
    ),
    ClientSpec(
        id="hiddify",
        name="Hiddify",
        family="sing-box",
        binaries=("Hiddify", "Hiddify.exe", "hiddify"),
        process_names=("Hiddify.exe", "Hiddify"),
        windows_paths=(
            r"%ProgramFiles%\Hiddify\Hiddify.exe",
            r"%LOCALAPPDATA%\Programs\Hiddify\Hiddify.exe",
        ),
        macos_apps=("Hiddify.app",),
        linux_paths=("/usr/bin/hiddify",),
        github_releases="https://github.com/hiddify/hiddify-app/releases",
    ),
    ClientSpec(
        id="nekoray",
        name="NekoRay / NekoBox",
        family="sing-box",
        binaries=("nekoray", "nekoray.exe", "nekobox", "nekobox.exe"),
        process_names=("nekoray.exe", "nekobox.exe", "nekoray", "nekobox"),
        windows_paths=(
            r"%ProgramFiles%\nekoray\nekoray.exe",
            r"%LOCALAPPDATA%\Programs\nekoray\nekoray.exe",
        ),
        macos_apps=("nekoray.app", "nekobox.app"),
        linux_paths=("/usr/bin/nekoray",),
        github_releases="https://github.com/MatsuriDayo/nekoray/releases",
    ),
    ClientSpec(
        id="mihomo-core",
        name="Mihomo / Clash Meta CLI",
        family="mihomo/clash",
        binaries=("mihomo", "mihomo.exe", "clash-meta", "clash-meta.exe"),
        process_names=("mihomo.exe", "mihomo", "clash.exe", "clash-meta.exe"),
        windows_paths=(),
        macos_apps=(),
        linux_paths=("/usr/local/bin/mihomo", "/usr/bin/mihomo"),
        github_releases="https://github.com/MetaCubeX/mihomo/releases",
    ),
    ClientSpec(
        id="sing-box-core",
        name="sing-box CLI",
        family="sing-box",
        binaries=("sing-box", "sing-box.exe"),
        process_names=("sing-box.exe", "sing-box"),
        windows_paths=(),
        macos_apps=(),
        linux_paths=("/usr/local/bin/sing-box", "/usr/bin/sing-box"),
        github_releases="https://github.com/SagerNet/sing-box/releases",
    ),
)

CLIENT_MAP: dict[str, ClientSpec] = {c.id: c for c in KNOWN_CLIENTS}


def _list_running_process_names() -> set[str]:
    names: set[str] = set()
    sys_name = platform.system().lower()
    try:
        if sys_name == "windows":
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                check=False,
            )
            for line in out.stdout.splitlines():
                if line.startswith('"'):
                    proc = line.split('"', 2)[1].strip().lower()
                    if proc:
                        names.add(proc)
        else:
            out = subprocess.run(
                ["ps", "-eo", "comm="],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
                check=False,
            )
            for line in out.stdout.splitlines():
                proc = pathlib.Path(line.strip()).name.lower()
                if proc:
                    names.add(proc)
    except Exception:
        pass
    return names


def _expand_windows_path(pattern: str) -> pathlib.Path:
    expanded = os.path.expandvars(pattern)
    return pathlib.Path(expanded)


def _detect_active_local_proxy() -> str | None:
    """Read-only check for an active loopback proxy (Windows Internet Settings or env vars)."""
    for env_key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        val = os.environ.get(env_key, "").strip()
        if val and ("127.0.0.1" in val or "localhost" in val):
            return val

    if platform.system().lower() == "windows":
        try:
            import winreg  # stdlib on Windows

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                if enabled == 1:
                    server, _ = winreg.QueryValueEx(key, "ProxyServer")
                    server_str = str(server).strip()
                    if server_str and ("127.0.0.1" in server_str or "localhost" in server_str):
                        return server_str
        except Exception:
            pass
    return None


def detect_local_clients(
    *,
    running_procs: set[str] | None = None,
    extra_search_paths: list[pathlib.Path] | None = None,
    active_local_proxy: str | None = None,
    check_system_proxy: bool = True,
) -> dict[str, Any]:
    """Detect whether the user already has Clash Verge Rev or similar clients installed/running."""
    sys_name = platform.system().lower()
    procs = running_procs if running_procs is not None else _list_running_process_names()
    local_proxy = (
        active_local_proxy
        if active_local_proxy is not None
        else (_detect_active_local_proxy() if check_system_proxy else None)
    )

    detected: list[dict[str, Any]] = []
    for spec in KNOWN_CLIENTS:
        found_paths: list[str] = []
        for b in spec.binaries:
            w = shutil.which(b)
            if w and w not in found_paths:
                found_paths.append(w)

        if sys_name == "windows":
            for raw_p in spec.windows_paths:
                p = _expand_windows_path(raw_p)
                if p.is_file() and str(p) not in found_paths:
                    found_paths.append(str(p))
            # Check common Windows Start Menu / Desktop shortcuts for user-installed portable apps
            for base_env in ("APPDATA", "ProgramData"):
                base = os.environ.get(base_env)
                if not base:
                    continue
                sm = pathlib.Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
                if sm.is_dir():
                    for token in (spec.name.split()[0], spec.id):
                        for lnk in sm.glob(f"**/*{token}*.lnk"):
                            if str(lnk) not in found_paths:
                                found_paths.append(str(lnk))
                                break
        elif sys_name == "darwin":
            for app in spec.macos_apps:
                for root in (pathlib.Path("/Applications"), pathlib.Path.home() / "Applications"):
                    cand = root / app
                    if cand.exists() and str(cand) not in found_paths:
                        found_paths.append(str(cand))
        else:
            for raw_p in spec.linux_paths:
                p = pathlib.Path(raw_p)
                if p.is_file() and str(p) not in found_paths:
                    found_paths.append(str(p))

        if extra_search_paths:
            for ep in extra_search_paths:
                if ep.exists() and any(b.lower() == ep.name.lower() for b in spec.binaries):
                    found_paths.append(str(ep))

        is_running = any(p.lower() in procs for p in spec.process_names)
        if found_paths or is_running:
            detected.append(
                {
                    "id": spec.id,
                    "name": spec.name,
                    "family": spec.family,
                    "running": is_running,
                    "paths": found_paths,
                    "github_releases": spec.github_releases,
                }
            )

    has_existing = len(detected) > 0 or bool(local_proxy)
    if detected:
        advice = (
            f"检测到本机已存在同类客户端（{', '.join(d['name'] for d in detected)}），"
            "无需重复下载，可直接导入独立配置模板或用 `client update-ip` 同步临时 IP。"
        )
    elif local_proxy:
        advice = (
            f"未匹配到已知开源客户端安装路径，但检测到本机已启用本地代理 `{local_proxy}`"
            "（说明你可能正在使用其他代理平台）。如果现有平台支持导入自建节点，无需重复下载 Clash Verge Rev；"
            "若确需改用开源客户端，再确认运行 `client install --force`。"
        )
    else:
        advice = (
            "未检测到本地代理客户端或本地代理端口。推荐征得用户同意后安装开源客户端 Clash Verge Rev"
            "（官方 GitHub Releases 或系统包管理器）。"
        )

    return {
        "os": platform.system(),
        "has_existing_client": has_existing,
        "should_prompt_download": not has_existing,
        "active_local_proxy": local_proxy,
        "detected": detected,
        "recommended_client": {
            "id": "clash-verge-rev",
            "name": "Clash Verge Rev",
            "github_releases": CLIENT_MAP["clash-verge-rev"].github_releases,
            "install_command": get_install_command("clash-verge-rev"),
        },
        "advice": advice,
    }


def get_install_command(client_id: str = "clash-verge-rev", os_name: str | None = None) -> list[str] | None:
    spec = CLIENT_MAP.get(client_id)
    if not spec:
        return None
    target_os = (os_name or platform.system()).lower()
    if target_os == "windows" and spec.winget_id:
        return [
            "winget",
            "install",
            "--exact",
            "--id",
            spec.winget_id,
            "--accept-package-agreements",
            "--accept-source-agreements",
        ]
    if target_os == "darwin" and spec.brew_cask:
        return ["brew", "install", "--cask", spec.brew_cask]
    return None


def generate_clash_profile_template(
    *,
    proxy_name: str,
    server: str,
    port: int,
    proxy_type: str = "socks5",
    username: str | None = None,
    password: str | None = None,
    cipher: str | None = None,
    uuid: str | None = None,
    sni: str | None = None,
    flow: str | None = None,
    public_key: str | None = None,
    short_id: str | None = None,
    fingerprint: str | None = None,
    insecure: bool = False,
    udp: bool = True,
    bypass_ip: str | None = None,
) -> str:
    """Generate a clean standalone Clash Verge Rev / Mihomo YAML profile skeleton.

    Credentials remain placeholders unless explicitly supplied by the user.
    If `bypass_ip` is provided (recommended when `server` is a local tunnel such as
    127.0.0.1), injects a top DIRECT CIDR rule to prevent TUN self-looping during
    proxy-to-direct-to-VPS switching.
    """
    ptype = proxy_type.lower().strip()
    is_loopback = server.strip().lower() in {"127.0.0.1", "localhost", "::1"}
    lines = [
        "# Generated by gcp-vps-skill (standalone profile template)",
        "# Import into Clash Verge Rev / Nodex / Mihomo Party / FlClash as a local profile.",
        "# After nightly VM stop/start, run `gcpvps.py client update-ip --profile <file> --instance <vm>`",
        "# to refresh the ephemeral `server:` IP (or tunnel bypass IP) automatically.",
        "",
        "mixed-port: 7897",
        "allow-lan: false",
        "mode: rule",
        "log-level: info",
        "",
        "proxies:",
        f'  - name: "{proxy_name}"',
        f"    type: {ptype}",
        f"    server: {server}",
        f"    port: {port}",
    ]

    if ptype in {"socks5", "http"}:
        if username:
            lines.append(f'    username: "{username}"')
        if password:
            lines.append(f'    password: "{password}"')
        lines.append(f"    udp: {'true' if udp else 'false'}")
    elif ptype == "ss":
        lines.append(f"    cipher: {cipher or 'aes-256-gcm'}")
        lines.append(f'    password: "{password or "REPLACE_WITH_YOUR_PASSWORD"}"')
        lines.append(f"    udp: {'true' if udp else 'false'}")
    elif ptype == "trojan":
        lines.append(f'    password: "{password or "REPLACE_WITH_YOUR_PASSWORD"}"')
        lines.append(f"    sni: {sni or server}")
        lines.append(f"    udp: {'true' if udp else 'false'}")
    elif ptype == "vless":
        lines.append(f'    uuid: "{uuid or "REPLACE_WITH_YOUR_UUID"}"')
        lines.append("    network: tcp")
        lines.append("    tls: true")
        lines.append(f"    udp: {'true' if udp else 'false'}")
        if flow:
            lines.append(f"    flow: {flow}")
        lines.append(f"    servername: {sni or server}")
        if fingerprint or public_key:
            lines.append(f"    client-fingerprint: {fingerprint or 'chrome'}")
        if public_key:
            lines.append("    reality-opts:")
            lines.append(f"      public-key: {public_key}")
            if short_id:
                lines.append(f"      short-id: {short_id}")
    elif ptype == "hysteria2":
        lines.append(f'    password: "{password or "REPLACE_WITH_YOUR_PASSWORD"}"')
        lines.append(f"    sni: {sni or server}")
        if insecure:
            lines.append("    skip-cert-verify: true")
    else:
        if password:
            lines.append(f'    password: "{password}"')
        lines.append(f"    udp: {'true' if udp else 'false'}")

    rules_lines = [
        "",
        "proxy-groups:",
        '  - name: "GCP-VPS"',
        "    type: select",
        "    proxies:",
        f'      - "{proxy_name}"',
        "      - DIRECT",
        "",
        "rules:",
    ]
    if bypass_ip:
        rules_lines.append(
            f"  - IP-CIDR,{bypass_ip}/32,DIRECT,no-resolve # gcp-vps-bypass-ip"
        )
    elif is_loopback:
        rules_lines.append(
            "  # WARNING: Using a local tunnel (127.0.0.1). Add `- IP-CIDR,<YOUR_VPS_IP>/32,DIRECT,no-resolve` above to prevent TUN loops."
        )
    rules_lines.extend(
        [
            "  - DOMAIN-SUFFIX,local,DIRECT",
            "  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
            "  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
            "  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
            "  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
            "  - MATCH,GCP-VPS",
            "",
        ]
    )
    lines.extend(rules_lines)
    return "\n".join(lines)


def update_yaml_server_ip(
    yaml_text: str,
    new_ip: str,
    *,
    proxy_name: str | None = None,
) -> tuple[str, int]:
    """Update `server: <old>` inside a Clash/Mihomo YAML profile, plus any marked
    `# gcp-vps-bypass-ip` DIRECT CIDR rule for local tunnel profiles.

    If `proxy_name` is specified, only updates the `server:` belonging to that proxy entry
    (non-loopback) and any `# gcp-vps-bypass-ip` rule.
    """
    lines = yaml_text.splitlines(keepends=True)
    updated_count = 0
    in_target_proxy = proxy_name is None

    name_re = re.compile(r'^\s*-\s*name\s*:\s*["\']?([^"\'\r\n#]+?)["\']?\s*(?:#.*)?$')
    server_re = re.compile(r'^(\s*server\s*:\s*)([^\s#\r\n]+)(.*)$')
    bypass_re = re.compile(
        r'^(\s*-\s*IP-CIDR,)([^,/\r\n]+)(/32,DIRECT,no-resolve\s*#\s*gcp-vps-bypass-ip.*)$'
    )
    top_section_re = re.compile(r'^[a-zA-Z0-9_-]+\s*:')

    out_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        m_bypass = bypass_re.match(line)
        if m_bypass:
            ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            suffix = m_bypass.group(3).rstrip("\r\n")
            out_lines.append(f"{m_bypass.group(1)}{new_ip}{suffix}{ending}")
            updated_count += 1
            continue

        if proxy_name is not None:
            m_name = name_re.match(line)
            if m_name:
                in_target_proxy = m_name.group(1).strip() == proxy_name
            elif top_section_re.match(line) and not stripped.startswith("proxies:"):
                in_target_proxy = False

        if in_target_proxy:
            m_srv = server_re.match(line)
            if m_srv and m_srv.group(2).strip().lower() not in {"127.0.0.1", "localhost", "::1"}:
                ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
                suffix = m_srv.group(3).rstrip("\r\n")
                out_lines.append(f"{m_srv.group(1)}{new_ip}{suffix}{ending}")
                updated_count += 1
                continue

        out_lines.append(line)

    return "".join(out_lines), updated_count
