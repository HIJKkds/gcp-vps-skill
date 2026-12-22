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

## 三、常用命令速查

所有子命令均支持 `--json`（便于 Agent 结构化解析）和 `--project <PROJECT_ID>`；变更类子命令均支持 `--dry-run` 先预览实际执行的 `gcloud` 命令。

### 1. 环境体检、选项目与地区/费用测算

```bash
# 检查 gcloud CLI、登录态、默认项目、结算状态和 Compute Engine API（支持 Windows/macOS 安装路径自动兜底）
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

`create` 默认强制注入 `--network-tier=STANDARD`（每账号每月 200 GiB 免费出站）、`--boot-disk-type=pd-standard`（10 GiB）、临时外部 IPv4 及 `managed-by=gcp-vps-skill` 标签；误传 `PREMIUM` 或 SSD 盘会被安全护栏拦截。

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

# 启停或删除（实例名唯一时自动解析所在 zone）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py stop vps-tw
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py start vps-tw

# 安全切换节点地区：先自动停止其他运行中的托管实例，再启动（或新建）目标区实例
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py switch-region \
  --target-region asia-northeast1 \
  --create-if-missing \
  --dry-run
```

### 4. 配置 GCP 原生定时开关机（Instance Schedules）

原生定时策略由 Google Cloud 后台执行，本地电脑关机也会按时启停。

```bash
# 1) 首次使用前，给 Compute Engine Service Agent 补齐启停权限（否则策略挂上也会静默失效）
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py schedule grant-iam --dry-run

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
```

### 5. 项目漏费巡检

```bash
python .agents/skills/gcp-vps-skill/scripts/gcpvps.py audit
```

自动扫描并按风险分级报告：
- `[HIGH]` 使用 `PREMIUM` 高级网络的实例网卡（发往中国大陆约 0.23 USD/GiB）
- `[HIGH]` 闲置的保留静态外部 IPv4（未挂实例反而按 0.01 USD/小时收费）
- `[MEDIUM]` 同时处于 `RUNNING` 状态的多台实例、未挂定时策略的运行中实例、非 `pd-standard` 磁盘与未挂载的孤立磁盘

---

## 四、重要说明与参考文档

- **预算告警边界**：Google Cloud 结算里的 `Budgets & alerts` 默认**只会发邮件通知，不会自动停机**。完整价格明细、Always Free 规则、200 GiB 跨区共享流量说明与预算硬熔断思路见：
  - [费用、赠金与地区选型参考](.agents/skills/gcp-vps-skill/references/cost-and-regions.md)
  - [防超支护栏、定时策略 IAM 与预算熔断指南](.agents/skills/gcp-vps-skill/references/guardrails-and-budget.md)
- **合规范围**：本仓库仅负责 Google Cloud Compute Engine 基础设施生命周期与成本护栏管理，不包含任何具体网络代理协议或第三方一键脚本。

---

## 五、本地测试

```bash
python -m unittest discover -s tests -v
```
