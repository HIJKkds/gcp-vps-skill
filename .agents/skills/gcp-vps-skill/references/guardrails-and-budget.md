# 防超支护栏、定时策略 IAM 与预算熔断指南

## 1. 建机前必须锁死的三道底线

1. **网络层级必须是 `STANDARD`**
   - 控制台创建 VM 时默认勾选 `PREMIUM`。使用 `gcpvps.py create` 会强制注入 `--network-tier=STANDARD`。
   - 如果已有旧实例误开了 `PREMIUM`，运行 `gcpvps.py audit` 会标为 `HIGH` 风险；建议重建或在实例编辑页将网卡外部 IP 切为标准级。
2. **磁盘类型必须是 `pd-standard`**
   - 10 GiB 足够运行 Debian 12 / Ubuntu Minimal。不要额外开启自动快照策略，快照同样按容量收费。
3. **只用临时外部 IP（Ephemeral IPv4）**
   - 关机后临时 IP 自动释放，不再收取 `0.005 USD/小时`；开机时重新分配新 IP。
   - 闲置的保留静态 IP 会收 `0.01 USD/小时`（约 `7.30 USD/月`），运行 `gcpvps.py audit` 可一键查出并清理。

## 2. 原生定时开关机（Instance Schedules）的常见隐形坑

Google Cloud 支持直接把 CRON 启停策略挂在 VM 上（即使本地电脑和 Agent 都关着也会按时启停），但有一个极易踩坑的前提：

- Instance Schedule 并非以你的个人账号执行，而是由项目内的 **Compute Engine Service Agent** 执行：
  ```text
  service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com
  ```
- 如果未给该 Service Agent 授予 `compute.instances.start` 和 `compute.instances.stop` 权限（包含在 `roles/compute.instanceAdmin.v1` 中），**策略可以正常挂载成功，但到点时不会真正开关机**。
- 使用 `gcpvps.py schedule grant-iam` 可自动查询当前项目的 `PROJECT_NUMBER` 并补齐该绑定：
  ```bash
  gcloud projects add-iam-policy-binding <PROJECT_ID> \
    --member="serviceAccount:service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com" \
    --role="roles/compute.instanceAdmin.v1"
  ```
- 注意：Instance Schedule 的 `--region` 必须与 VM 所在区域一致；此外一个区域下创建好策略后，可复用到同区域内的多台实例。

## 3. 预算告警与硬封顶（重要边界）

- **核心事实**：Google Cloud 结算控制台里的 **Budgets & alerts（预算与提醒）默认只发邮件或推送 Pub/Sub，绝对不会自动停机或断网**。
- 推荐基础设置：
  1. 打开 Google Cloud Console → `Billing（结算）` → `Budgets & alerts（预算与提醒）`。
  2. 新建预算，金额设为你当月可接受上限（例如 AI Pro 用户设为 `10 USD`），勾选按赠金扣减前/后的实际需求配置阈值提醒（如 `50%`、`80%`、`95%`）。
- 进阶硬封顶思路（防半夜异常跑流量反薅信用卡）：
  1. 在 Pub/Sub 创建一个 Topic，并在预算规则中勾选“将通知关联到 Pub/Sub 主题”。
  2. 部署一个轻量 Cloud Run Function 订阅该 Topic，解析预算消息里的 `costAmount` 与 `budgetAmount`：
     - **温和熔断**：当费用达到阈值（如 90%–95%）时，调用 Compute Engine API 停止所有带 `managed-by=gcp-vps-skill` 标签的 VM（官方教程：`Control resource usage with notifications`）。
     - **极端硬熔断**：直接调用 Cloud Billing API 解除当前项目的结算账号绑定（官方教程：`Disable billing usage with notifications`），会立即终止项目内全部计费服务。

## 4. 200 GiB 免费出站流量红线

- Standard Tier 的 **200 GiB/月** 免费出站额度按**整个结算账号跨区域汇总**计算，不是每个区域或每台机器单独送 200 GiB。
- 避免用来下载大体积文件、挂 BT/PT 或把私人节点分享给他人，以免流量飙升超出免费额度。
- 可定期在 Google Cloud Console → `Billing` → `Reports`（按 SKU 分组）或 `Monitoring` → `VM Instances` → `Sent bytes` 核对当月已用出站流量。
