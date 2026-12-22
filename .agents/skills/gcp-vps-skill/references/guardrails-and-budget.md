# 防超支护栏、定时策略 IAM 与预算熔断指南

## 1. 建机前必须锁死的底线与内置预检

1. **网络层级必须是 `STANDARD`**
   - 控制台创建 VM 时默认勾选 `PREMIUM`。使用 `gcpvps.py create` 会强制注入 `--network-tier=STANDARD`。
   - 如果已有旧实例误开了 `PREMIUM`，运行 `gcpvps.py audit` 会标为 `HIGH` 风险；建议重建或在实例编辑页将网卡外部 IP 切为标准级。
2. **磁盘类型必须是 `pd-standard`**
   - 10 GiB 足够运行 Debian 12 / Ubuntu Minimal。不要额外开启自动快照策略，快照同样按容量收费。
3. **只用临时外部 IP（Ephemeral IPv4）**
   - 关机后临时 IP 自动释放，不再收取 `0.005 USD/小时`；开机时重新分配新 IP。
   - 保留静态 IP 即使挂在已关机的 VM 上也会继续按 `0.005 USD/小时` 计费；一旦解绑或删机后未释放（`RESERVED` 闲置态）更会涨到 `0.01 USD/小时`（约 `7.30 USD/月`）。运行 `gcpvps.py audit` 可一键巡检识别闲置静态 IP 并提示处理（只读报告，不会自动删除资源）。
4. **写入前内置预检与未知价格保护**
   - `create` 与 `switch-region --create-if-missing` 在实际创建实例前，会自动执行内置前置校验（网络、登录、项目、结算绑定、Compute API 及目标区 `CPUS` / `IN_USE_ADDRESSES` 配额；若同时指定 `--schedule`，还会复核 Service Agent 启停权限），任一必需项失败或状态未知即中止写入。
   - 对未收录的机型、区域或磁盘类型（`pricing_known=false`），建机默认暂停，不会回退套用低价估算；只有用户手动核对官方报价并确认费用后，才可追加 `--accept-unknown-price`。
   - 默认附加 `--no-service-account --no-scopes`（不挂项目默认服务账号），最小化机内凭据暴露面。

## 2. 资源归属隔离、预览绑定（`plan_id`）与切区回滚

1. **托管标签隔离（`managed-by=gcp-vps-skill`）**
   - `start` / `stop` / `delete`、`schedule attach` / `detach`、`firewall open --instance`，以及所有 SSH 通道（`ssh`、`bootstrap`、`maintain`、`traffic --via-ssh`）默认只允许操作带 `managed-by=gcp-vps-skill` 标签的实例。
   - 若确实要操作非托管实例，必须由用户逐台核对实例名、可用区与归属后，再显式追加 `--allow-unmanaged`（切区目标为 `--allow-unmanaged-target`）。
2. **破坏性操作绑定预览计划（`plan_id`）**
   - `delete`、`schedule delete`、`firewall close` 必须先运行 `--dry-run --json` 获取预览结果与 `plan_id`，由用户核对项目、资源 ID、受影响范围（删机时包含**全部启动盘与额外数据盘**的 `autoDelete` 标记）后，再用相同参数追加 `--confirm-delete --plan-id <PLAN_ID>` 执行。
   - 正式执行前脚本会重读云端资源并重新计算 `plan_id`；若对象 ID、磁盘清单或规则配置在预览后发生变化，立即拒绝执行并要求重新预览。
   - 注意：`--keep-boot-disk` 仅保留启动盘，不保护额外挂载且 `autoDelete=true` 的数据盘；需保留全部磁盘请用 `--keep-all-disks`（保留的磁盘会继续按月产生存储费）。
3. **防火墙 VPC 隔离与共享标签保护**
   - `firewall open` 默认限定 `--network default`（可显式指定其他 VPC），按同 VPC + 目标标签列出 `affected_instances` 与 `shared_targets`。若标签命中除当前指定目标外的实例（或未托管实例），默认阻断并建议改用独立标签；确需共享标签须核对清单后传入 `--allow-shared-tag --plan-id <PLAN_ID>`。
   - 若新建防火墙规则成功但给实例打标签失败，脚本会自动核对新建规则 ID 并尝试清理回滚。`firewall close` 仅允许删除经核验带 `Managed by gcp-vps-skill` 托管描述的规则。
4. **切区全链路回滚与超时核对**
   - `switch-region` 先检查目标冲突、价格和目标区配额，再进入写流程；无论是在中途解绑旧时间表、停旧机还是启动/新建目标机失败，都会按逆序逐项尝试恢复已完成的操作，且单条回滚失败不会跳过后续恢复项，最后汇总未恢复清单。
   - 写步骤发生超时后，会先按实例 ID 核对云端真实状态再决定是否回滚，避免目标机已启动却误重启旧机。切区只管启停/新建，**绝不自动迁移磁盘或机内数据**。

## 3. 原生定时开关机（Instance Schedules）的常见隐形坑

Google Cloud 支持直接把 CRON 启停策略挂在 VM 上（即使本地电脑和 Agent 都关着也会按时启停，注意实际触发可能比计划晚最多 15 分钟），但有一个极易踩坑的前提：

- Instance Schedule 并非以你的个人账号执行，而是由项目内的 **Compute Engine Service Agent** 执行：
  ```text
  service-<PROJECT_NUMBER>@compute-system.iam.gserviceaccount.com
  ```
- 如果未给该 Service Agent 授予 `compute.instances.start` 和 `compute.instances.stop` 权限，**策略可以正常挂载成功，但到点时不会真正开关机**。
- `gcpvps.py schedule grant-iam` **默认只输出管理员授权命令预览（含最小权限自定义角色方案）**，不会静默修改项目 IAM；日常 Agent 不应常驻项目 IAM 写权限。如需由管理员确认后直接应用 `roles/compute.instanceAdmin.v1`，需显式追加 `--apply`。
- 权限校验支持核验项目级无条件自定义角色的真实 `includedPermissions`（含 `compute.instances.start` 与 `compute.instances.stop` 且角色未被删除即判定为 `OK`）；带 IAM 条件（condition）的绑定一律保守标为 `UNKNOWN`，不会直接放行。
- 首次配好后，次日请在 Google Cloud 审计日志中核对一次真实开关机记录。
- 注意：Instance Schedule 的 `--region` 必须与 VM 所在区域一致；切区停用旧机时，`switch-region` 会默认先解绑其他托管机（含已停机旧机）上核验为 `instanceSchedulePolicy` 的时间表（不触碰快照/放置策略，也不改动未托管实例策略），避免次日旧机被自动唤醒造成双开。删除时间表策略需先 `--dry-run --json` 获取 `plan_id`，确认无实例绑定后再用 `--confirm-delete --plan-id <PLAN_ID>` 执行。

## 4. 预算告警与硬封顶（重要边界）

- **核心事实**：Google Cloud 结算控制台里的 **Budgets & alerts（预算与提醒）默认只发邮件或推送 Pub/Sub，绝对不会自动停机或断网**；即使配置支出上限（Spend caps）也不会暂停已有计算与存储资源的持续开销，且预算通知本身存在延迟，无法承诺绝对零超支。
- 推荐基础设置：
  1. 打开 Google Cloud Console → `Billing（结算）` → `Budgets & alerts（预算与提醒）`。
  2. 新建预算，金额设为你当月可接受上限（例如 AI Pro 用户设为 `10 USD`），勾选按赠金扣减前/后的实际需求配置阈值提醒（如 `50%`、`80%`、`95%`）。
- 进阶硬封顶思路（防半夜异常跑流量反薅信用卡）：
  1. 在 Pub/Sub 创建一个 Topic，并在预算规则中勾选“将通知关联到 Pub/Sub 主题”。
  2. 部署一个轻量 Cloud Run Function 订阅该 Topic，解析预算消息里的 `costAmount` 与 `budgetAmount`：
     - **温和熔断**：当费用达到阈值（如 90%–95%）时，调用 Compute Engine API 停止所有带 `managed-by=gcp-vps-skill` 标签的 VM（官方教程：`Control resource usage with notifications`）。
     - **极端硬熔断**：直接调用 Cloud Billing API 解除当前项目的结算账号绑定（官方教程：`Disable billing usage with notifications`），会立即终止项目内全部计费服务。

## 5. 200 GiB 免费出站流量红线

- Standard Tier 的 **200 GiB/月** 免费出站额度按**整个结算账号跨区域汇总**计算，不是每个区域或每台机器单独送 200 GiB。
- 避免用来下载大体积文件、挂 BT/PT 或把私人节点分享给他人，以免流量飙升超出免费额度。
- 可定期在 Google Cloud Console → `Billing` → `Reports`（按 SKU 分组）或 `Monitoring` → `VM Instances` → `Sent bytes` 核对当月已用出站流量。
