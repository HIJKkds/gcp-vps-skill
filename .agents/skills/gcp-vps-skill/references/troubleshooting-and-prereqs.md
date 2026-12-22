# 易卡点前置资格检查与排错手册

在执行任何可能卡死、报错或触发扣费的步骤前，先对照下表核对用户资格，不满足时先清晰提示并给出一键修复入口，不要盲目执行。

## 1. 全链路易卡点与前置检查清单

| 阶段 | 常见卡点 | 先查什么资格 | 不满足时如何提示用户 |
| --- | --- | --- | --- |
| **0. 账号与赠金资格** | 以为开通 Google One AI Pro 就会自动免扣费，实际上还没领取/绑定开发者赠金，或选错了没绑结算的项目 | 询问用户是否已开通 Google AI Pro / Ultra 并领取每月开发者赠金；运行 `projects --with-billing` 确认目标项目 `billingEnabled=true` | 明确说明未绑定结算账号无法开 Compute Engine，给出控制台链接 `https://console.cloud.google.com/billing/linkedaccount?project=<PROJECT_ID>`，提示务必用**同一个 Google 账号**领取赠金并绑定结算 |
| **1. 本机网络与代理校验** | 国内直连超时、代理不可达、HTTPS 代理证书校验失败，或使用了带账号密码的明文 HTTP 代理 | `preflight` / `doctor` 测试 `oauth2.googleapis.com:443` 或代理连通性；HTTPS 代理会先校验 TLS 证书与主机名再发送认证头，带密码的明文 HTTP 代理直接拒绝 | 提示开启无密码本地回环代理/TUN，或配置证书有效且主机名匹配的 HTTPS 代理；**绝不在聊天或命令行日志中粘贴带密码的代理地址** |
| **2. `gcloud` CLI 安装** | Windows `winget install Google.CloudSDK` 弹 UAC 授权、解包耗时 3–6 分钟，且装完后当前 IDE 的 PATH 未刷新 | `doctor` 自动扫描 PATH 及 Windows/macOS 默认安装目录 | 安装前提前提醒会弹 UAC 授权且耗时数分钟；装完由 `gcpvps.py` 自动兜底路径，无需重启编辑器 |
| **3. Compute Engine API & 区域配额** | 项目未开 API 直接跑 `list`/`create` 失败；或新账号/未完成结算验证导致区域 `CPUS`/`IN_USE_ADDRESSES` 配额为 0 或指标缺失 | `preflight --region <target>` 与 `create` / `switch-region --create-if-missing` 内置预检会自动核查 API、结算及两项配额余量（缺失即报 `UNKNOWN` 阻断） | API 未开则先跑 `enable-api`（首次约 30–60 秒）；配额为 0 或缺失则提示核对结算验证、换其他地区或去 `IAM & Admin → Quotas` 核验提额 |
| **4. 建机与防反薅底线** | 误用默认 `PREMIUM` 网络（发往国内约 0.23 USD/GiB）、误开 SSD、误留静态外部 IP（绑定已关机 VM 仍收 0.005 USD/h，解绑闲置 `RESERVED` 收 0.01 USD/h），或选用了未收录价格的机型/地区 | `create` 前先跑 `estimate` 对照赠金档位，再用 `--dry-run` 让用户确认；未收录规格会自动暂停建机 | 明确告知亚太 24h 常开约 11.1–12.7 刀（需定时关机压进 10 刀 Pro 赠金），美西免费区虽免算力硬盘但外部 IPv4 仍约 2.4–3.7 刀/月；未知价格须用户手动核对官方报价后再追加 `--accept-unknown-price` |
| **5. 定时开关机静默失效** | `Instance Schedule` 挂载成功，但到点从不开关机 | 运行 `preflight --for-schedule` 或 `audit` 检查 `service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com` 权限（支持核验无条件项目自定义角色的 `includedPermissions`；带条件角色保守报 `UNKNOWN`） | 缺权限时先运行 `schedule grant-iam` 预览最小权限自定义角色命令或管理员授权命令（默认只预览，确认执行 `instanceAdmin.v1` 需管理员追加 `--apply`），再绑定策略 |
| **6. SSH / `bootstrap` / `maintain`** | 实例刚创建几秒连接被拒；或目标实例不带 `managed-by=gcp-vps-skill` 标签被拦截 | 建机完成后先等 10–15 秒待 `sshd` 完成首次启动；所有 SSH 入口默认校验实例托管标签 | 首次断连提示等待 10–15 秒重试；若确需访问非托管机器，逐台核对实例名/可用区并获用户授权后再追加 `--allow-unmanaged` |
| **7. 流量查询资格** | `traffic` 调 Cloud Monitoring API 报 HTTP 403（未开 `monitoring.googleapis.com`）；或 `vnstat` 刚装完前几分钟暂无采样数据 | 默认走 Cloud Monitoring API；遇 403 提示启用 `monitoring.googleapis.com` 或切 `traffic --via-ssh --instance <vm>`（受托管标签限制） | 提醒 Monitoring 口径为网卡层统计，最终账单以 Billing Reports 为准；Standard 200 GiB 为全账号跨区共享 |
| **8. 客户端接入与 YAML 同步** | 重复引导下载客户端；单行分享链接解析失败；多节点 YAML 重名、字段乱序或内联格式导致 `update-ip` 拒写 | **先问用户本机是否已有代理客户端 + 跑 `client detect`**；优先导出完整 `.yaml` 走文件导入；多节点文件必须显式传 `--proxy-name` | 本机已有客户端/活跃代理时绝不催下载；`update-ip` 遇重名或非块状格式会主动拒写以保护其他节点，建议改用本工具导出的独立配置文件 |
| **9. 删除、防火墙与切区拦截** | `delete` / `schedule delete` / `firewall close` 报缺少或失效的 `--plan-id`；`firewall open` 报命中 `shared_targets`；`switch-region` 中途报错或超时 | 破坏性操作先跑 `--dry-run --json` 拿 `plan_id` 并核对项目/ID/全部磁盘；防火墙先查同 VPC 下的 `shared_targets` | 资源在预览后有变化须重新 `--dry-run --json` 拿新 `plan_id`；共享标签优先改用独立标签，确需共享须核对后传 `--allow-shared-tag --plan-id <PLAN_ID>`；切区超时或失败后先核查回滚报告、云端实例状态、时间表与账单再决定是否重试 |
