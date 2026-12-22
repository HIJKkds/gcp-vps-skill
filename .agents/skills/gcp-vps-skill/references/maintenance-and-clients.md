# 建机后初始化、流量监控与开源客户端对接指南

## 1. 建机后可选初始化模块（`bootstrap`）

针对 `e2-micro`（1 GiB 内存 + Standard 公网路由）的真实痛点，本 Skill 提供可按需组合的幂等初始化模块（全部支持 `--dry-run` 先审阅完整脚本）。与 `ssh`、`maintain`、`traffic --via-ssh` 一样，`bootstrap` 默认仅允许访问带 `managed-by=gcp-vps-skill` 标签的托管实例；确需访问非托管机器须由用户核对后显式追加 `--allow-unmanaged`。

| 模块参数 | 作用 | 推荐度 |
| --- | --- | --- |
| `--swap 1024` | 创建 1 GiB Swap 文件并设 `vm.swappiness=20`，防止 1G 内存更新软件或编译时 OOM 死机 | 强烈推荐（`e2-micro` 必备） |
| `--bbr` | 开启 Linux 内核 TCP BBR + `fq` 队列调度，明显改善跨海公网路由吞吐与丢包恢复 | 强烈推荐 |
| `--vnstat` | 安装轻量级网卡流量守护进程 `vnstat`，按日/按月持久化记录出入站字节数 | 强烈推荐（配合 `traffic --via-ssh`） |
| `--unattended-upgrades` | 开启 Debian/Ubuntu 自动安全补丁更新 | 推荐 |
| `--fail2ban` | 防公网 SSH 暴力扫描封禁 | 按需可选 |
| `--harden-ssh` | 禁用 SSH 密码登录，仅允许密钥登录（写入前自动 `sshd -t` 校验） | 按需可选 |

快捷预设 `--preset basic` 等价于 `--bbr --swap 1024 --vnstat --unattended-upgrades`。

## 2. 查看已用流量（盯紧 200 GiB Standard 免费红线）

支持两种互补通道：

1. **云端 Cloud Monitoring API（默认）**：
   ```bash
   python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic
   # 指定单台实例或最近 7 天：
   python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic --instance vps-tw --days 7
   ```
   - 直接用 `gcloud auth print-access-token` 查询 `compute.googleapis.com/instance/network/sent_bytes_count` 与 `received_bytes_count`，按本月 1 号至今汇总并计算占 200 GiB 的百分比（`<70% OK` / `70%-90% WARN` / `>=90% CRITICAL`）。
   - 注意：Monitoring 统计的是 VM 网卡层发送字节数（近似互联网出站，含少量内网/管理流量）；最终计费以 Google Cloud Console → Billing Reports 为准。
2. **机内 `vnstat` / `/proc/net/dev`（`--via-ssh` 兜底）**：
   ```bash
   python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic --via-ssh --instance vps-tw
   ```
   - 适合刚建机、未开启 Monitoring API，或想核对机内真实网卡计数时使用（默认仅限托管实例，非托管实例需显式 `--allow-unmanaged`）。

## 3. 开源客户端接入规范（先检后装 + 临时 IP 自动同步）

### 3.1 强制“先问用户 + 本机检测”双保险，再决定是否提示下载
由于用户可能安装了便携版、小众客户端或当前未启动的代理软件，**不能只依赖脚本里的硬编码指纹库**。在引导用户下载 Clash Verge Rev 等开源客户端前，Agent **必须同时完成两步**：
1. 先向用户确认：“你本机是否已经有常用的代理/节点客户端（如 Clash Verge、Nodex、Mihomo Party、FlClash、v2rayN 等）？”
2. 执行本机探测（同时扫描常见客户端指纹与活跃本地回环代理端口）：
```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client detect
```
- 会自动扫描本机是否已安装或正在运行以下常见客户端，以及 Windows/环境变量里是否已有活跃本地代理端口：
  - Clash/Mihomo 生态：**Clash Verge Rev**、Nodex、Clash Party / Mihomo Party、FlClash、Clash Nyanpasu、Clash for Windows、Mihomo CLI
  - sing-box / v2ray 生态：**v2rayN**、Hiddify、NekoRay / NekoBox、sing-box CLI
- **如果用户已有或本机检测到同类客户端 / 活跃代理**：直接复用现有软件，不重复下载。
- **如果用户确认没有且本机未检测到**：先向用户展示官方开源地址与安装命令预览（`client install --dry-run`），征得用户明确同意后再执行 `client install --yes`（Windows 走 `winget install --exact --id ClashVergeRev.ClashVergeRev`，macOS 走 `brew install --cask clash-verge-rev`）。

### 3.2 切换链路注意（旧代理 → 真实流量 → VPS）与防自环
用户把客户端从原有代理切换到新 VPS 时，本机流量必然经过 **`旧代理流量 → 真实直连流量 → 新 VPS 流量`** 的切换窗口，因此要区分两种接入形态：
- **方式 A（日常主力推荐：客户端直连 VPS 公网端口）**：客户端内核（Mihomo / sing-box）断开旧节点后，由内核自带直连 socket 经真实网络直接连上 VPS 公网 IP，天然免疫 TUN 模式自环，切换无感且不需要本机额外常驻隧道进程。
- **方式 B（临时零安装验证：本机 SSH SOCKS5 隧道 `127.0.0.1:10808`）**：
  - 仅用于快速验证新机器通不通，不建议长期当主力（切换配置瞬间旧 SSH 连接会被 `Connection reset`、裸 SSH 易受跨境限速/TCP-over-TCP 衰减）。
  - 导出配置时**必须**传 `--bypass-ip <VPS_IP>`（或同时传 `--server 127.0.0.1 --instance <vm>` 自动填充），在 `rules:` 顶部写入 `IP-CIDR,<VPS_IP>/32,DIRECT,no-resolve`，防止开 TUN 模式时本机 `ssh` 流量回环进客户端导致死锁。

### 3.3 导入方式建议与“临时 IP + 定时开关机”同步
- **优先导出完整 `.yaml` 文件走本地文件导入**：实测部分客户端（如 Nodex / Clash Verge Rev）直接粘贴单行 `vless://`、`hysteria2://` 分享链接时，偶尔会因为扩展查询参数解析失败而导入报错；通过 `client export-profile --output <file.yaml>` 生成标准 Mihomo YAML 后走**文件导入**最稳定。
- 因为保留静态外部 IPv4 只要仍绑定在已关机实例上仍按 `0.005 USD/小时` 计费，一旦解绑或删机后闲置（`RESERVED`）更会涨到 `0.01 USD/小时`（约 `7.30 USD/月`），本 Skill 强烈推荐使用**临时外部 IP**（或配合免费 DDNS + 开机自动上报 IP）。每天开机后 IP 变化时，只需：
1. 首次生成独立 Clash/Mihomo YAML 模板（不改动系统全局代理，不覆盖用户现有配置）：
   ```bash
   python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client export-profile \
     --instance vps-tw \
     --type socks5 \
     --port 1080 \
     --output ~/gcp-vps-tw.yaml
   ```
   *(按你在 VPS 上自建的服务类型调整 `--type` 与 `--port`，并在本地安全填入你自己的认证凭据后导入客户端。)*
2. 每次开机换新 IP 后，一键把最新临时 IP 写回该本地配置文件（写前自动备份 `.bak`；原文件与 `.bak` 均拒绝符号链接并设置为当前用户专属权限——POSIX `0600` / Windows `icacls`）：
   ```bash
   python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client update-ip \
     --profile ~/gcp-vps-tw.yaml \
     --instance vps-tw
   ```
   - **配置解析与多节点保护边界**：`update-ip` 仅改写标准块状 YAML 列表（`proxies:` 下逐项以 `-` 分隔的节点块），不依赖 `name:` 与 `server:` 的书写顺序；若文件包含多个节点，必须显式传 `--proxy-name <节点名>`（混合回环节点与普通节点时同样强制要求）；遇到重名节点、单节点重复 `server:` 字段、流式内联写法（`{...}`）或无法判定归属的结构时，直接中止写回以防误改其他节点。
   - **脱敏要求**：`export-profile` 预览默认隐藏密码与 UUID（显示 `<REDACTED>`），推荐导出为空白模板文件后再由用户在本地手动填写凭据，切勿把明文凭据粘贴进对话日志；`--server` 与 `--bypass-ip` 仅接受纯 IP/域名，拒绝携带协议头或内嵌账号密码的 URL。
