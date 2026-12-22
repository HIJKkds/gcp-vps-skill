# gcp-vps-skill

> 🚧 仓库占位中（WIP）：用于存放管理 Google Cloud 私人 VPS 的 Agent Skill、详细配置教程与防超支建议。

## 计划提供的内容

- **Agent Skill（`SKILL.md`）**：让 AI Agent 接管 Google Cloud Compute Engine 实例的日常运维
  - 按作息定时开关机，压低算力与临时 IPv4 开支
  - 按需管理与切换节点地区（避免多台机器同时运行空耗赠金）
  - 建机与巡检防坑检查（Standard Tier 标准网络、标准磁盘、闲置静态 IP 排查）
- **详细文档与避坑建议**：
  - Google One AI 订阅赠金绑定与使用说明
  - 预算告警 + Pub/Sub + Cloud Run Function 自动熔断指南
  - 200 GiB 免费出站流量监控建议

## 目录规划

- `SKILL.md` — Agent Skill 主说明与调用约定（待完善）
- `docs/` — 详细部署教程、费用测算与防反薅指南（待补充）
