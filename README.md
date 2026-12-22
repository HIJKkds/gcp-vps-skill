# gcp-vps-skill

通过零第三方依赖的 Python 脚本封装官方 `gcloud` CLI，让 AI Agent（或你自己）按防坑默认配置管理 Google Cloud Compute Engine 私人 VPS：一键建机、定时开关机、安全切换节点地区、月成本测算与漏费巡检。

> 适用于利用 Google One AI 订阅每月发放的 Google Cloud 赠金（AI Pro 10 USD / Ultra 5x 40 USD / Ultra 20x 100 USD）抵扣个人云主机开支。

---

## 一、作为 Agent Skill 安装

1. **工作区方式**：克隆本仓库并在 Antigravity / Codex / Gemini CLI 中打开，`.agents/skills/gcp-vps-skill` 会自动被识别加载。
2. **全局安装**：将 `.agents/skills/gcp-vps-skill` 复制到 `~/.gemini/config/skills/gcp-vps-skill`（或 `~/.agents/skills/gcp-vps-skill`）。
3. **直接对话使用**：对 Agent 说“帮我用 gcp-vps-skill 检查环境、估算亚太区 16 小时/天的费用并建一台定时开关机的 VPS”，按交互提示确认即可。

---

## 二、前置依赖

- Python 3.10+（仅使用标准库，无需安装任何第三方包）
- 官方 [Google Cloud CLI (`gcloud`)](https://cloud.google.com/sdk/docs/install)：
  - Windows：`winget install --id Google.CloudSDK --exact`
  - macOS：`brew install --cask google-cloud-sdk`
- 已登录并绑定含赠金结算账户的 GCP 项目：
  ```bash
  gcloud auth login
  gcloud config set project <PROJECT_ID>
  gcloud services enable compute.googleapis.com
  ```

---

## 三、安全护栏与常用命令速查

建议显式传入 `--project <PROJECT_ID>`，使用 `--json` 获取结构化输出，先用 `--dry-run` 核对变更（预览可能读取云端元数据）。项目隔离和最小权限 IAM 仍然必要，资源标签与确认参数用于降低误操作风险、不代替人工授权。

核心安全机制（与脚本行为保持一致）：
- **写入前内置预检**：`create` 与 `switch-region --create-if-missing` 写入前会自动复核网络、登录、项目、结算绑定、Compute API 与目标区 CPU / IPv4 配额（指定 `--schedule` 时同步校验 Service Agent 启停权限）；未知价格默认暂停，需人工核对官方报价后追加 `--accept-unknown-price`。
- **托管资源隔离**：`start` / `stop` / `delete`、`schedule attach` / `detach`、`firewall open --instance` 以及全部 SSH 类入口（`ssh`、`bootstrap`、`maintain`、`traffic --via-ssh`）默认仅操作带 `managed-by=gcp-vps-skill` 标签的实例；非托管实例须逐台核对并经用户明确授权后传 `--allow-unmanaged`。
- **预览计划绑定（`plan_id`）**：`delete`、`schedule delete`、`firewall close` 及命中共享标签的 `firewall open` 必须先运行 `--dry-run --json` 拿到 `plan_id`，执行时重读云端资源比对项目、资源 ID 与磁盘/规则明细，有变化即中止并要求重新预览。
- **切区全链路回滚**：切区任一步骤（解绑、停机、启动/新建）失败时按逆序尝试恢复已完成操作；遇超时先按实例 ID 核对云端真实状态再决定是否回滚，不迁移机内数据。
- **代理与本地凭据防护**：HTTPS 代理先校验 TLS 证书与主机名再发送认证头，带密码的明文 HTTP 代理直接拒绝；导出配置预览默认脱敏，落盘文件与 `.bak` 备份拒绝符号链接并设置当前用户专属权限（POSIX `0600` / Windows `icacls`）。

### 1. 前置资格体检（`preflight` / `doctor`）、选项目与费用测算

首次配置时可单独运行 `preflight`。实际执行 `create` 或切区新建时，脚本会在写入前检查网络、登录、项目、结算绑定、Compute API 和目标区 CPU / IPv4 配额。指定时间表时还检查服务代理授权。必需项失败或无法核实时中止。脚本不验证赠金余额、实际抵扣或机房库存。

代理探测仅在验证 HTTPS 代理证书及主机名后才发送代理认证信息。带密码的明文 HTTP 代理会被拒绝。不要把代理凭据发给 Agent。

```bash
# 全链路前置资格检查（推荐首次上手或换新区域前先跑）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py preflight --region asia-east1 --for-schedule

# 基础环境体检（支持 Windows/macOS 安装路径自动兜底）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py doctor

# 查看当前账号下的项目及结算绑定状态，并选定默认项目、启用 Compute Engine API
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py projects --with-billing
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py set-project <PROJECT_ID>
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py enable-api

# 查看推荐地区预设（亚太低延迟区 + 美区 Always Free 区）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py presets

# 测算月花费与赠金结余（示例：台湾 e2-micro，每天开 16 小时，10G 标准盘，对照 10 刀赠金）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py estimate \
  --region asia-east1 \
  --machine-type e2-micro \
  --hours-per-day 16 \
  --disk-gb 10 \
  --credit 10
```

### 2. 防坑建机（默认锁死安全配置）

`create` 默认强制注入 `--network-tier=STANDARD`（每结算账号跨区共享每月 200 GiB 免费出站）、`--boot-disk-type=pd-standard`（10 GiB）、临时外部 IPv4、`--no-service-account --no-scopes`（最小权限，不挂项目默认服务账号）及 `managed-by=gcp-vps-skill` 标签；误传 `PREMIUM` 或 SSD 盘会被安全护栏拦截，未知机型直接标记“无法估价”绝不回退套用低价估算。

未知价格会暂停建机。核对官方报价并确认费用后，可以追加 `--accept-unknown-price`，其他预检照常执行。Spot 和抢占式实例通常不能使用月度赠金抵扣。

```bash
# 先 dry-run 预览命令与 16h/24h 月估算
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py create \
  --name vps-tw \
  --region asia-east1 \
  --machine-type e2-micro \
  --disk-gb 10 \
  --dry-run

# 确认无误后去掉 --dry-run 执行；如需更低算力价可追加 --spot
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py create \
  --name vps-tw \
  --region asia-east1
```

### 3. 实例管理与安全切地区

```bash
# 查看实例状态、公网 IP、网络层级、磁盘和定时策略
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py list

# 启停（实例名唯一时自动解析所在 zone）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py stop vps-tw
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py start vps-tw

# 安全切换节点地区：先自动停止其他运行中的托管实例，再启动（或新建）目标区实例
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py switch-region \
  --target-region asia-northeast1 \
  --create-if-missing \
  --dry-run
```

切区会尝试恢复已完成的解绑和停机操作，包括中途失败时。超时或恢复失败时，应先核查实例、时间表和账单再重试。旧机磁盘会保留，数据不会自动迁移。

**删除确认有变化**　`delete`、`schedule delete` 和 `firewall close` 都需要同一操作预览返回的 `plan_id`。下面的示例删除 VM 并保留所有磁盘。

```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py delete vps-tw --keep-all-disks --dry-run --json
# 用户核对项目、实例 ID 和全部磁盘后，将 PLAN_ID 替换为上一步输出的值
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py delete vps-tw --keep-all-disks --confirm-delete --plan-id PLAN_ID
```

执行时重新读取资源并比较计划。发现变化要重新预览确认。保留磁盘仍会产生费用。省略保留选项时，标记为 `autoDelete` 的启动盘及数据盘可能随实例删除。计划 ID 仅用于检测变化，不代替人工授权。

`ssh`、`bootstrap`、`maintain` 和 `traffic --via-ssh` 默认仅访问带托管标签的实例。确需访问其他实例时，逐台核对并明确授权后再传入 `--allow-unmanaged`。

### 4. 配置 GCP 原生定时开关机（Instance Schedules）

原生定时策略由 Google Cloud 后台执行，本地电脑关机也会按时启停。

```bash
# 1) 预览 Compute Engine Service Agent 授权命令（默认只给预览与最小权限自定义角色方案；确需直接应用 instanceAdmin.v1 才追加 --apply）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule grant-iam

# 2) 创建区域定时策略（示例：北京时间早 8 点开机、凌晨 1 点关机）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule create \
  --name daily-sleep \
  --region asia-east1 \
  --start-cron "0 8 * * *" \
  --stop-cron "0 1 * * *" \
  --timezone "Asia/Shanghai"

# 3) 绑定到实例
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule attach \
  --policy daily-sleep \
  --instance vps-tw

# 4) 删除时间表策略（先预览拿到 plan_id，核对策略 ID 与绑定实例为空后再删）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule delete \
  --name daily-sleep --region asia-east1 --dry-run --json
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule delete \
  --name daily-sleep --region asia-east1 --confirm-delete --plan-id PLAN_ID
```

### 5. 建机后初始化、防火墙与日常维护

```bash
# 按需勾选初始化模块（--preset basic = BBR + 1G Swap + vnstat + 自动安全更新）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py bootstrap vps-tw --preset basic --dry-run
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py bootstrap vps-tw --bbr --swap 1024 --vnstat --fail2ban --harden-ssh

# 请把示例来源替换成实际获准访问的地址。开放全网需另加 --allow-public
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall open \
  --name allow-vps-https --ports tcp:443,udp:443 --tag vps-edge \
  --source-ranges 203.0.113.5/32 --instance vps-tw --dry-run

# 关闭托管防火墙规则（先预览拿到 plan_id，核对规则 ID 与托管标记后再删）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall close \
  --name allow-vps-https --dry-run --json
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py firewall close \
  --name allow-vps-https --confirm-delete --plan-id PLAN_ID

# 一键远程巡检（负载/内存/Swap/磁盘/BBR/流量；追加 --upgrade 可同步做系统更新）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py maintain vps-tw
```

防火墙规则默认作用于 `default` 网络（可用 `--network` 指定其他 VPC）。预览会列出同 VPC 下的 `affected_instances` 和 `shared_targets`：优先为目标机使用独立标签；若确实要覆盖额外目标，须先核对清单再追加 `--allow-shared-tag --plan-id PLAN_ID`。如果建规则成功但给实例打标签失败，脚本会自动尝试清理刚创建的同 ID 规则。`firewall close` 仅允许删除经核验带 `Managed by gcp-vps-skill` 托管标记的规则。

### 6. 查看已用流量（对照 200 GiB 免费红线）

```bash
# 方式 A：通过 Google Cloud Monitoring API 汇总本月 1 号至今出站/入站流量与 200 GiB 占比
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic

# 方式 B：通过 SSH 直接读取机内 vnstat（或 /proc/net/dev）流量统计
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py traffic --via-ssh --instance vps-tw
```

### 7. 本地开源客户端检测、引导安装与临时 IP 同步（Clash Verge Rev 等）

使用独立配置文件。更新 IP 支持本工具生成的块状 YAML 节点列表，多节点文件请指定 `--proxy-name`。重名、重复地址字段或无法判定归属时停止写入。安装客户端前先询问并检测本机现有客户端。

```bash
# 1) 先扫描本机是否已安装或运行同类客户端
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client detect

# 2) 若本机没有，可先预览官方安装命令（Windows WinGet / macOS Brew），确认后再加 --yes
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client install --client clash-verge-rev --dry-run

# 3) 生成独立 Clash/Mihomo YAML 配置模板，并在每天定时重启换新临时 IP 后一键同步 server 字段
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client export-profile \
  --instance vps-tw --type socks5 --port 1080 --output ~/gcp-vps-tw.yaml
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py client update-ip \
  --profile ~/gcp-vps-tw.yaml --instance vps-tw
```

### 8. 项目漏费巡检

```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py audit
```

自动扫描并按风险分级报告（只读巡检，不会自动修改或删除资源）：
- `[HIGH]` 使用 `PREMIUM` 高级网络的实例网卡（发往中国大陆约 0.23 USD/GiB）
- `[HIGH]` 闲置的保留静态外部 IPv4（未挂实例反而按 0.01 USD/小时收费）
- `[HIGH]` 已挂载定时开关机策略但 Compute Engine Service Agent 缺少 `compute.instances.start`/`stop` 权限
- `[MEDIUM]` 同时处于 `RUNNING` 状态的多台实例、未挂定时策略的运行中实例、非 `pd-standard` 磁盘与未挂载的孤立磁盘

---

## 四、重要说明与参考文档

- **预算告警边界**：Google Cloud 结算里的 `Budgets & alerts` 默认**只会发邮件通知，不会自动停机**。完整价格明细、Always Free 规则、200 GiB 跨区共享流量说明与运维/客户端指南见：
  - [费用、赠金与地区选型参考](.agents/skills/gcp-vps-skill/references/cost-and-regions.md)
  - [防超支护栏、定时策略 IAM 与预算熔断指南](.agents/skills/gcp-vps-skill/references/guardrails-and-budget.md)
  - [建机后初始化、流量监控与开源客户端对接指南](.agents/skills/gcp-vps-skill/references/maintenance-and-clients.md)
  - [易卡点前置资格检查与排错手册](.agents/skills/gcp-vps-skill/references/troubleshooting-and-prereqs.md)
- **合规范围**：本仓库仅负责 Google Cloud Compute Engine 基础设施生命周期、标准 Linux 维护、流量监控与开源客户端本地配置管理，不内置第三方代理协议一键脚本，也不修改用户系统全局代理设置。

---

## 五、本地测试

仓库内置全离线单元测试套件（`tests/test_gcpvps.py` 常规功能与回归 + `tests/test_safety.py` 安全边界与故障恢复，全部通过 mock 运行，不会访问或改动真实 GCP 资源）：

```bash
python -m unittest discover -s tests -v
```
