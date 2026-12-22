# GCP VPS 费用、赠金与地区选型参考

> 注：以下参考价口径截至 **2026-12-22**（美元），取自 Google Cloud 官方 Compute Engine / Disk / VPC / Network Service Tiers 公开价目表。实际扣费以结算账号页面与最新 SKU 价格为准，未计税费、汇率、快照或额外服务。

## 1. Google One AI 订阅每月开发者赠金档位

符合条件的 Google One AI 订阅整合了 Google Developer Program 每月开发者云赠金（与消费端 AI 点数分开）：

| 订阅档位 | 每月赠金额度 | 领取与有效规则 |
| --- | --- | --- |
| Google AI Plus / 普通存储会员 | 无 | - |
| Google AI Pro | 10 USD / 月 | 每笔自发放起有效 12 个月 |
| Google AI Ultra (5x) | 40 USD / 月 | 每笔自发放起有效 12 个月 |
| Google AI Ultra (20x) | 100 USD / 月 | 每笔自发放起有效 12 个月 |

**领取与适用边界（易踩坑）**：
- 需用订阅账号先加入 Google Developer Program，再到 `https://me.developers.google.com/benefits` 选择结算账号并勾选 `Always use this billing account` 才会按月自动入账（加入前的月份不补发，家庭组成员不能各领一份）。
- 开发者赠金可抵扣合资格的**普通按需 Compute Engine** 费用；**Spot / 抢占式实例在标准赠金排除项中**，不建议拿 Spot 去抵月度赠金。
- 符合新客试用条件的用户还可另获一次 300 USD / 90 天免费试用金（不能抵 AI Studio 的 Gemini API；自 2026-11-16 起新开试用或升级付费的账户也不能抵原 Vertex AI / Gemini 平台服务）。

## 2. 推荐地区预设与精确参考价（2026-12-22）

以下按每月 730 小时、普通按需无付费许可 Linux `e2-micro` + 10 GiB 单区 `pd-standard` + 1 个临时公网 IPv4 + `Standard` 网络（出站 ≤ 200 GiB）估算，为赠金抵扣前预算：

| 地区代码 | 位置 | 默认可用区 | 算力单价 (USD/h) | 10 GiB 标准盘/月 | 24h 常开 | 16h/天 | Always Free |
| --- | --- | --- | ---: | ---: | ---: | ---: | :---: |
| `asia-east1` | 台湾彰化 | `asia-east1-b` | 0.009699 | 0.40 | 11.13 | 7.55 | 否 |
| `asia-southeast1` | 新加坡 | `asia-southeast1-b` | 0.010333 | 0.44 | 11.63 | 7.90 | 否 |
| `asia-northeast1` | 日本东京 | `asia-northeast1-b` | 0.010746 | 0.52 | 12.01 | 8.18 | 否 |
| `asia-east2` | 香港 | `asia-east2-a` | 0.011720 | 0.498 | 12.71 | 8.63 | 否 |
| `us-west1` | 美国俄勒冈 | `us-west1-b` | 0* | 0* | 3.65 | 2.43 | **是** |
| `us-central1` | 美国爱荷华 | `us-central1-a` | 0* | 0* | 3.65 | 2.43 | **是** |
| `us-east1` | 美国南卡罗来纳 | `us-east1-b` | 0* | 0* | 3.65 | 2.43 | **是** |

*\*美国三个合资格地区（俄勒冈、爱荷华、南卡罗来纳）按结算账号汇总共享每月 1 台非抢占式 `e2-micro` 的算力时长与 30 GB-月标准永久盘额度；多建机器不会翻倍。*

## 3. 四项主要成本规则

1. **算力**：按需算力每次开机最低计 1 分钟，之后按秒计费；云端真正停机（`STOP`）后不收 CPU 费用，只关 SSH 窗口不会停机。
2. **公网 IPv4**：
   - 运行中普通实例的外部 IPv4 约 **0.005 USD/小时**（满月约 3.65 USD，每账号每月含 1 小时免费）；Spot / 抢占式实例在用外部 IPv4 约 **0.0025 USD/小时**。美区 Always Free 默认**不免**外部 IPv4 费。
   - **临时外部 IP（Ephemeral）**：停机后自动释放，停机期间不计费。
   - **静态外部 IP（Static）**：只要仍绑定在 VM 上，**即使 VM 已关机也仍按在用价 0.005 USD/小时持续计费**；若解绑或删机后单独保留闲置（`RESERVED`），则按双倍惩罚价 **0.01 USD/小时**（约 7.30 USD/月）计费。
3. **磁盘**：`pd-standard` 停机照常计费；不同地区单价略有差异（如台湾 0.04、新加坡 0.044、香港 0.0498、东京 0.052 USD/GiB·月）。
4. **出站流量（Egress）**：
   - 普通公网入站（Ingress）免费。
   - **Standard Tier（本 Skill 强制默认）**：每个结算账号跨区域共享每月前 **200 GiB 免费互联网出站**；超过 200 GiB 后按**来源地区**分档计费（0–10 TiB 首档：上述亚洲四区约 **0.11 USD/GiB**，美国三区约 **0.085 USD/GiB**；超过 10 TiB 后进入更低阶梯价，请以 Pricing Calculator 为准）。
   - **Premium Tier（控制台默认）**：不含 Standard 200 GiB 免费出站；发往中国大陆（不含香港）不享 Always Free 1 GiB 免费量，自第 1 字节起首档 **0.23 USD/GiB**（仅 50 GiB 即 11.50 USD）。
