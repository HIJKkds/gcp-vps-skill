# GCP VPS 费用、赠金与地区选型参考

> 注：以下价格基于 Google Cloud 官方常规按需参考价（美元），实际扣费以 Google Cloud 控制台结算页面及最新 SKU 价格为准。

## 1. Google One AI 订阅每月赠金档位

Google One AI 订阅已整合 Google Developer Program 福利，每月发放的开发者赠金绑定到同账号 Google Cloud 结算账户后，可用于 Gemini API 以及 Compute Engine 等大多数 Google Cloud 服务：

| 订阅档位 | 每月赠金额度 | 累计与有效期 |
| --- | --- | --- |
| Google AI Plus | 无 | - |
| Google AI Pro | 10 USD / 月 | 未用完按月累计，单笔有效期 12 个月 |
| Google AI Ultra (5x) | 40 USD / 月 | 未用完按月累计，单笔有效期 12 个月 |
| Google AI Ultra (20x) | 100 USD / 月 | 未用完按月累计，单笔有效期 12 个月 |

## 2. 推荐地区预设

| 地区代码 | 位置 | 默认可用区 | 适用场景 | Always Free 资格 |
| --- | --- | --- | --- | --- |
| `asia-east1` | 台湾彰化 | `asia-east1-b` | 亚太低延迟主力 | 否 |
| `asia-east2` | 香港 | `asia-east2-a` | 华南/东南极低延迟 | 否 |
| `asia-northeast1` | 日本东京 | `asia-northeast1-b` | 亚太稳定主力 | 否 |
| `asia-southeast1` | 新加坡 | `asia-southeast1-b` | 东南亚/备用亚太节点 | 否 |
| `us-west1` | 美国俄勒冈 | `us-west1-b` | 极低成本 / 美区服务 | **是** |
| `us-central1` | 美国爱荷华 | `us-central1-a` | 极低成本 / 美区服务 | **是** |
| `us-east1` | 美国南卡罗来纳 | `us-east1-b` | 美东低成本节点 | **是** |

## 3. Compute Engine 四项主要成本拆分

### 3.1 算力（按小时计费，关机不计费）
- 亚太区（`asia-east1` / `asia-northeast1` / `asia-southeast1` 等）：
  - `e2-micro`（2 共享 vCPU / 1 GiB RAM）：约 **0.0097 USD/小时**（730 小时满月约 **7.08 USD**）
  - `e2-small`（2 共享 vCPU / 2 GiB RAM）：约 **0.0194 USD/小时**（730 小时满月约 **14.16 USD**）
- 美区（`us-west1` 等）：
  - `e2-micro`：约 **0.0084 USD/小时**（满月约 **6.13 USD**）；在三个 Always Free 指定区中，每自然月提供 1 台非抢占式 `e2-micro` 的累计运行小时数免费额度。
  - `e2-small`：约 **0.0168 USD/小时**（满月约 **12.26 USD**）。
- Spot VM（抢占式实例）：
  - 算力价通常约为按需价的 45%–60%（例如 `e2-micro` 约 **0.0050 USD/小时**，满月约 **3.65 USD**），但谷歌资源紧张时可能被随时抢占停机。

### 3.2 公网 IPv4（最容易被忽略的成本）
- **运行中实例绑定的外部 IPv4**：约 **0.005 USD/小时**（满月约 **3.65 USD**）。
  - 即使是美区 Always Free 的 `e2-micro`，默认也**不免**外部 IPv4 费用。
  - 使用**临时外部 IP（Ephemeral IP）**时，实例关机后会释放 IP，关机期间不再收取 IPv4 费用。
- **保留但未挂载到运行中实例的静态外部 IPv4**：约 **0.01 USD/小时**（满月约 **7.30 USD**），比开机状态还贵一倍。本 Skill 默认严禁保留静态 IP。

### 3.3 硬盘（关机期间照常计费）
- **标准永久性磁盘（`pd-standard`，HDD）**：基准约 **0.04 USD/GiB·月**。
  - 10 GiB 系统盘约 **0.40 USD/月**；30 GiB 约 **1.20 USD/月**。
  - 美区 Always Free 区域合计包含 **30 GiB-月**免费标准磁盘额度。
- 避免使用默认的 `pd-balanced` 或 `pd-ssd`（单价高 2.5–4 倍且不享受免费额度）。

### 3.4 网络出站流量（Egress）
- **入站流量（Ingress）全部免费**。
- **Standard Tier（标准级网络，本 Skill 强制默认）**：
  - 每个结算账号每月自带前 **200 GiB 免费互联网出站流量**（**全区域汇总计算**，非每台机器单独 200 GiB）。
  - 超出 200 GiB 后常规地区约 **0.085 USD/GiB** 起（直连中国大陆方向按高阶梯费率最高约 0.23 USD/GiB）。
- **Premium Tier（高级网络，控制台建机默认）**：
  - 几乎无免费额度（仅 1 GiB），常规地区约 **0.12 USD/GiB** 起，**发往中国大陆（不含香港）高达 0.23 USD/GiB**。

## 4. 典型方案月账单测算（对照 AI Pro 10 USD/月）

假设全部使用 `Standard` 网络（出站 ≤ 200 GiB）、`10 GiB pd-standard` 磁盘与临时 IPv4：

- **亚太 `e2-micro`（24 小时常开）**：`7.08 + 3.65 + 0.40 ≈ 11.13 USD/月`（略超 10 USD 约 1.1 USD）
- **亚太 `e2-micro`（每天开 16 小时、睡眠停机 8 小时）**：`4.72 + 2.43 + 0.40 ≈ 7.55 USD/月`（10 USD 赠金结余约 2.45 USD）
- **亚太 `e2-micro`（每天开 18 小时、停机 6 小时）**：`5.31 + 2.74 + 0.40 ≈ 8.45 USD/月`（10 USD 赠金结余约 1.55 USD）
- **美西 `us-west1` Always Free `e2-micro`（24 小时常开）**：算力与磁盘免费，仅外部 IPv4 约 `3.65 USD/月`（结余约 6.35 USD）
- **美西 `us-west1` Always Free `e2-micro`（每天开 16 小时）**：仅外部 IPv4 约 `2.43 USD/月`（结余约 7.57 USD）
