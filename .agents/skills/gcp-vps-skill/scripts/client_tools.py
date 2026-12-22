"""Local open-source proxy/network client detection, install guidance, and
Clash Verge Rev / Mihomo profile template & ephemeral IP sync utilities.

Safety & UX principles:
- ALWAYS detect whether the user already has a compatible client installed/running
  BEFORE prompting or attempting to download/install a new one.
- NEVER modify global OS proxy settings or overwrite existing user profiles without backup.
"""

from __future__ import annotations

import dataclasses
import ipaddress
import json
import os
import pathlib
import platform
import re
import shutil
import subprocess
import urllib.parse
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


def redact_proxy_url(raw: str) -> str:
    """Strip any embedded username/password from a proxy URL before display or logging."""
    text = raw.strip()
    if not text:
        return ""
    candidate = text if "://" in text else f"http://{text}"
    try:
        parsed = urllib.parse.urlsplit(candidate)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        if host:
            scheme = f"{parsed.scheme}://" if "://" in text else ""
            return f"{scheme}{host}{port}"
    except ValueError:
        pass
    if "@" in text:
        return text.rsplit("@", 1)[-1]
    return "<redacted-proxy>"


_URL_CRED_RE = re.compile(
    r"((?:https?|socks5h?|socks4a?|ftp)://)([^\s/@'\"]+):([^\s/@'\"]*)@",
    re.IGNORECASE,
)
_BARE_USERPASS_RE = re.compile(
    r"(?<=[\s=,'\"])([A-Za-z0-9._%+-]+):([^\s/@'\"`]{2,})@([A-Za-z0-9.\[\]-]+(?::\d+)?)"
)
_BEARER_RE = re.compile(r"(Authorization\s*:\s*Bearer\s+)[^\s'\"]+", re.IGNORECASE)
_OAUTH_TOKEN_RE = re.compile(r"\bya29\.[A-Za-z0-9._-]{10,}\b")
_SECRET_FLAG_RE = re.compile(r"(--(?:password|uuid|token|secret)=)([^\s]+)", re.IGNORECASE)


def sanitize_text(text: str) -> str:
    """Redact embedded URL credentials, bearer/OAuth tokens, and secret CLI flags from text."""
    if not text:
        return text
    cleaned = _URL_CRED_RE.sub(r"\1<REDACTED>@", text)
    cleaned = _BARE_USERPASS_RE.sub(r"<REDACTED>@\3", cleaned)
    cleaned = _BEARER_RE.sub(r"\1<REDACTED>", cleaned)
    cleaned = _OAUTH_TOKEN_RE.sub("<REDACTED_TOKEN>", cleaned)
    cleaned = _SECRET_FLAG_RE.sub(r"\1<REDACTED>", cleaned)
    return cleaned


def validate_server_host(server: str) -> str:
    """Validate that a proxy server value is a plain IP/hostname (never a URL with credentials or multiline)."""
    val = server.strip()
    if not val:
        raise ValueError("`--server` 不能为空。")
    if any(ch in val for ch in ("\r", "\n", "\t", " ")) or "://" in val or "@" in val:
        raise ValueError(
            "`--server` 仅接受纯 IP 或域名（严禁传入含协议头、空白字符或内嵌凭据的 URL）。"
        )
    try:
        ipaddress.ip_address(val)
    except ValueError:
        if not re.fullmatch(r"[A-Za-z0-9_](?:[A-Za-z0-9_.-]*[A-Za-z0-9_.])?", val):
            raise ValueError("服务器必须为纯 IP 地址或主机名。") from None
    return val


_WINDOWS_USER_SID_CACHE: str | None = None


def _get_windows_user_sid() -> str | None:
    global _WINDOWS_USER_SID_CACHE
    if _WINDOWS_USER_SID_CACHE is not None:
        return _WINDOWS_USER_SID_CACHE or None
    try:
        completed = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if completed.returncode == 0:
            # Output format: "DOMAIN\User","S-1-5-21-..."
            parts = [p.strip().strip('"') for p in completed.stdout.strip().split(",")]
            if len(parts) >= 2 and parts[-1].startswith("S-1-"):
                _WINDOWS_USER_SID_CACHE = parts[-1]
                return _WINDOWS_USER_SID_CACHE
    except Exception:
        pass
    _WINDOWS_USER_SID_CACHE = ""
    return None


def _restrict_windows_acl(path: pathlib.Path) -> None:
    """Restrict a Windows file's ACL to the current user (and SYSTEM) with inheritance removed."""
    sid = _get_windows_user_sid()
    if sid:
        principal = f"*{sid}:F"
    else:
        user = os.environ.get("USERNAME", "")
        domain = os.environ.get("USERDOMAIN", "")
        if not user:
            raise OSError("无法识别当前 Windows 用户以设置文件专属权限。")
        principal = f"{domain}\\{user}:F" if domain else f"{user}:F"
    completed = subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", principal],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    if completed.returncode != 0:
        raise OSError(
            f"设置 Windows 专属文件权限失败 (icacls exit {completed.returncode}): "
            f"{sanitize_text((completed.stderr or completed.stdout).strip())}"
        )


def write_private_text(path: pathlib.Path, content: str) -> None:
    """Atomically write a text file with owner-only permissions (POSIX 0600, Windows ACL).
    Refuses symlink targets and avoids truncating an existing file before permissions are applied.
    """
    if path.is_symlink():
        raise ValueError(f"安全护栏已拦截：拒绝向符号链接路径写入敏感配置（{path}）。")
    path.parent.mkdir(parents=True, exist_ok=True)

    import secrets as _secrets

    tmp_name = f".{path.name}.{os.getpid()}.{_secrets.token_hex(6)}.tmp"
    tmp_path = path.parent / tmp_name
    try:
        if os.name != "nt":
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            fd = os.open(str(tmp_path), flags, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(content)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, path)
            os.chmod(path, 0o600)
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            fd = os.open(str(tmp_path), flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            _restrict_windows_acl(tmp_path)
            os.replace(tmp_path, path)
            _restrict_windows_acl(path)
    except Exception:
        try:
            if tmp_path.exists() or tmp_path.is_symlink():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _detect_active_local_proxy() -> str | None:
    """Read-only check for an active loopback proxy (Windows Internet Settings or env vars).
    Always redacts any embedded credentials.
    """
    for env_key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        val = os.environ.get(env_key, "").strip()
        if val and ("127.0.0.1" in val or "localhost" in val):
            return redact_proxy_url(val)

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
                        return redact_proxy_url(server_str)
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
        f'  - name: {json.dumps(proxy_name, ensure_ascii=False)}',
        f"    type: {ptype}",
        f"    server: {server}",
        f"    port: {port}",
    ]

    if ptype in {"socks5", "http"}:
        if username:
            lines.append(f'    username: {json.dumps(username, ensure_ascii=False)}')
        if password:
            lines.append(f'    password: {json.dumps(password, ensure_ascii=False)}')
        lines.append(f"    udp: {'true' if udp else 'false'}")
    elif ptype == "ss":
        lines.append(f"    cipher: {cipher or 'aes-256-gcm'}")
        lines.append(f'    password: {json.dumps(password or "REPLACE_WITH_YOUR_PASSWORD", ensure_ascii=False)}')
        lines.append(f"    udp: {'true' if udp else 'false'}")
    elif ptype == "trojan":
        lines.append(f'    password: {json.dumps(password or "REPLACE_WITH_YOUR_PASSWORD", ensure_ascii=False)}')
        lines.append(f"    sni: {sni or server}")
        lines.append(f"    udp: {'true' if udp else 'false'}")
    elif ptype == "vless":
        lines.append(f'    uuid: {json.dumps(uuid or "REPLACE_WITH_YOUR_UUID")}')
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
        lines.append(f'    password: {json.dumps(password or "REPLACE_WITH_YOUR_PASSWORD", ensure_ascii=False)}')
        lines.append(f"    sni: {sni or server}")
        if insecure:
            lines.append("    skip-cert-verify: true")
    else:
        if password:
            lines.append(f'    password: {json.dumps(password, ensure_ascii=False)}')
        lines.append(f"    udp: {'true' if udp else 'false'}")

    rules_lines = [
        "",
        "proxy-groups:",
        '  - name: "GCP-VPS"',
        "    type: select",
        "    proxies:",
        f'      - {json.dumps(proxy_name, ensure_ascii=False)}',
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


def _is_loopback_host(val: str) -> bool:
    cleaned = val.strip().strip("\"'").lower()
    return cleaned in {"127.0.0.1", "localhost", "::1"}


def update_yaml_server_ip(
    yaml_text: str,
    new_ip: str,
    *,
    proxy_name: str | None = None,
    allow_multiple: bool = False,
) -> tuple[str, int]:
    """Edit only the block-list format used by this skill, without reformatting YAML.

    Each dash starts a new mapping, regardless of the order of its keys.
    Refuse ambiguous or unsupported structures before making any file changes.
    """
    new_ip = validate_server_host(new_ip)
    lines = yaml_text.splitlines(keepends=True)
    section = ""
    entries: list[dict[str, tuple[int, str]]] = []
    bypass_lines: list[int] = []
    seen_proxies = False
    item_indent: int | None = None
    field_indent = 0
    field_re = re.compile(r"([a-zA-Z0-9_-]+)\s*:\s*(.*)$")
    server_re = re.compile(r"^(\s*(?:-\s+)?server\s*:\s*)([^\s#]+)(.*)$")
    bypass_re = re.compile(
        r"^(\s*-\s*IP-CIDR,)([^,/\r\n]+)(/32,DIRECT,no-resolve\s*#\s*gcp-vps-bypass-ip.*)$"
    )
    unsupported = "配置结构不明确，仅支持独立的块状 proxies 列表，未修改任何节点。"
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0 and not stripped.startswith("-"):
            key = field_re.fullmatch(stripped)
            section = key[1] if key else ""
            if section == "proxies":
                if seen_proxies or (key[2] and not key[2].startswith("#")):
                    raise ValueError(unsupported)
                seen_proxies = True
            continue
        if section == "rules" and bypass_re.match(line):
            bypass_lines.append(idx)
        if section != "proxies":
            continue
        if "\t" in line[:indent]:
            raise ValueError(unsupported)
        dash = re.match(r"^-( +)", stripped)
        if dash and (item_indent is None or indent == item_indent):
            item_indent = indent
            field_indent = indent + dash.end()
            entries.append({})
            stripped = stripped[dash.end():]
        elif not entries or indent < field_indent:
            raise ValueError(unsupported)
        elif indent > field_indent:
            # Nested settings (e.g. reality-opts) are not node addresses.
            continue
        match = field_re.fullmatch(stripped)
        if not match:
            raise ValueError(unsupported)
        key, value = match.groups()
        if key not in {"name", "server"}:
            continue
        if key in entries[-1]:
            raise ValueError(unsupported)
        scalar = re.fullmatch(r"""("[^"\\]*"|'[^']*'|[^"'#&*!|>{}\[\]]+?)(?:\s+#.*)?""", value)
        if not scalar:
            raise ValueError(unsupported)
        value = scalar[1].strip().strip("\"'")
        if not value or (key == "server" and (not server_re.match(line) or " " in value)):
            raise ValueError(unsupported)
        entries[-1][key] = (idx, value)

    if not entries or any("name" not in e or "server" not in e for e in entries):
        raise ValueError(unsupported)
    names = [e["name"][1] for e in entries]
    if len(set(names)) != len(names):
        raise ValueError("存在重名节点，请先确保每个节点名称唯一。")
    if not proxy_name and len(entries) > 1 and not allow_multiple:
        raise ValueError("配置包含多个节点，请用 --proxy-name 指定唯一目标。")
    selected = [e for e in entries if proxy_name is None or e["name"][1] == proxy_name]
    if not selected:
        return yaml_text, 0
    target_server_lines = {
        e["server"][0] for e in selected if not _is_loopback_host(e["server"][1])
    }
    update_bypass = bool(bypass_lines) and (
        len(entries) == 1 or any(_is_loopback_host(e["server"][1]) for e in selected)
    )
    if update_bypass and (
        len(bypass_lines) > 1 or sum(_is_loopback_host(e["server"][1]) for e in entries) > 1
    ):
        raise ValueError("多条隧道或绕行规则无法唯一对应，未修改配置。")

    updated_count = 0
    out_lines: list[str] = []
    for idx, line in enumerate(lines):
        if update_bypass and idx in bypass_lines:
            m_bypass = bypass_re.match(line)
            assert m_bypass is not None
            ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            suffix = m_bypass.group(3).rstrip("\r\n")
            out_lines.append(f"{m_bypass.group(1)}{new_ip}{suffix}{ending}")
            updated_count += 1
            continue
        if idx in target_server_lines:
            m_srv = server_re.match(line)
            assert m_srv is not None
            ending = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            suffix = m_srv.group(3).rstrip("\r\n")
            out_lines.append(f"{m_srv.group(1)}{new_ip}{suffix}{ending}")
            updated_count += 1
            continue
        out_lines.append(line)

    return "".join(out_lines), updated_count
