# 易卡点前置资格检查与排错手册

在执行任何可能卡死、报错或触发扣费的步骤前，先对照下表核对用户资格，不满足时先清晰提示并给出一键修复入口，不要盲目执行。

## 1. 全链路易卡点与前置检查清单

| 阶段 | 常见卡点 | 先查什么资格 | 不满足时如何提示用户 |
| --- | --- | --- | --- |
| **0. 账号与赠金资格** | 以为开通 Google One AI Pro 就会自动免扣费，实际上还没领取/绑定开发者赠金，或选错了没绑结算的项目 | 询问用户是否已开通 Google AI Pro / Ultra 并领取每月开发者赠金；运行 `projects --with-billing` 确认目标项目 `billingEnabled=true` | 明确说明未绑定结算账号无法开 Compute Engine，给出控制台链接 `https://console.cloud.google.com/billing/linkedaccount?project=<PROJECT_ID>`，提示务必用**同一个 Google 账号**领取赠金并绑定结算 |
| **1. 本机网络资格** | 国内直连执行 `gcloud auth login` 或 `gcloud projects list` 卡死超时 | `preflight` / `doctor` 先测 `oauth2.googleapis.com:443` 连通性与终端代理 | 立即提示开启可用本地代理或 TUN 模式（必要时在终端设置 `HTTPS_PROXY`）后再重试 |
| **2. `gcloud` CLI 安装** | Windows `winget install Google.CloudSDK` 弹 UAC 授权、解包耗时 3–6 分钟，且装完后当前 IDE 的 PATH 未刷新 | `doctor` 自动扫描 PATH 及 Windows/macOS 默认安装目录 | 安装前提前提醒会弹 UAC 授权且耗时数分钟；装完由 `gcpvps.py` 自动兜底路径，无需重启编辑器 |
| **3. Compute Engine API & 区域配额** | 项目未开 API 直接跑 `list`/`create` 失败；或新账号/未完成结算验证导致区域 `CPUS`/`IN_USE_ADDRESSES` 配额为 0（报 `QUOTA_EXCEEDED`） | 运行 `preflight --region <target>` 检查 `compute.googleapis.com` 与目标区 `CPUS`、`IN_USE_ADDRESSES` 余量 | API 未开则先跑 `enable-api`（首次约 30–60 秒）；配额为 0 则提示先核对结算验证、换其他地区或去 `IAM & Admin → Quotas` 提额 |
| **4. 建机与防反薅底线** | 误用默认 `PREMIUM` 网络（发往国内约 0.23 USD/GiB）、误开 SSD、误留静态外部 IP（绑定已关机 VM 仍收 0.005 USD/h，解绑闲置 `RESERVED` 收 0.01 USD/h） | `create` 前先跑 `estimate` 对照赠金档位，再用 `--dry-run` 让用户确认配置 | 明确告知亚太 24h 常开约 11.1–12.7 刀（需定时关机压进 10 刀 Pro 赠金），美西免费区虽免算力硬盘但外部 IPv4 仍约 2.4–3.7 刀/月 |
| **5. 定时开关机静默失效** | `Instance Schedule` 挂载成功，但到点从不开关机 | 运行 `preflight --for-schedule` 或 `audit` 检查 `service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com` 是否具备 `compute.instances.start`/`stop` 权限 | 缺权限时先运行 `schedule grant-iam` 预览最小权限自定义角色命令或管理员授权命令（默认只预览，确认执行 `instanceAdmin.v1` 需管理员追加 `--apply`），再绑定策略 |
| **6. 建机后首次 SSH / `bootstrap`** | 实例刚创建几秒就执行 SSH，报 `Remote side unexpectedly closed network connection`；首次 SSH 需生成密钥并写项目 metadata | 建机完成后先等 10–15 秒待 `sshd` 完成首次启动；Windows 下由 `gcpvps.py` 自动用单行 Base64 封装多行远程脚本 | 如首次连接被远端断开，提示等待 10–15 秒后重试即可 |
| **7. 流量查询资格** | `traffic` 调 Cloud Monitoring API 报 HTTP 403（未开 `monitoring.googleapis.com`）；或 `vnstat` 刚装完前几分钟暂无采样数据 | 默认走 Cloud Monitoring API；遇 403 提示启用 `monitoring.googleapis.com` 或切 `traffic --via-ssh --instance <vm>` | 提醒 Monitoring 口径为网卡层统计，最终账单以 Billing Reports 为准；Standard 200 GiB 为全账号跨区共享 |
| **8. 客户端接入与切换** | 重复引导用户下载客户端；单行分享链接部分客户端解析失败；本地 SSH 隧道在 `旧代理→真实流量→VPS` 切换时断连或 TUN 自环 | **先问用户本机是否已有代理客户端 + 跑 `client detect`**；优先导出完整 `.yaml` 走文件导入；明确区分「直连 VPS 端口（主力）」和「本地隧道（仅临时测试且必加 `--bypass-ip`）」 | 本机已有客户端/活跃代理时绝不催下载；若确实需要下载 Clash Verge Rev，先 `--dry-run` 展示官方链接和命令，经用户确认后再 `--yes` |
