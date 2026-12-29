---
name: bubusentry-product-benchmark
description: Benchmark-first product discovery and UX design workflow for BubuSentry. Use BEFORE proposing solutions or writing code whenever discussing new requirements, UI/UX redesigns, information architecture, alert/incident/oncall workflows, policy/permission models, or commercial copy. Researches how mature commercial products (PagerDuty, Incident.io, Flashduty, Datadog, Grafana OnCall, Linear, Stripe) solve the problem, then recommends a boundary-respecting BubuSentry approach.
---

# BubuSentry 需求前置标杆调研指南

本 Skill 落地 `AGENTS.md` 铁律第 13 条：**讨论需求或交互方案时，先查清楚成熟商业产品怎么做，再结合 BubuSentry 边界给出建议，而不是闭门造车。**

## 1. 触发时机与例外

- **必须先触发**：
  - 新功能/新模块规划、用户提出“太密了 / 不好用 / 应该怎么设计”等交互反馈；
  - 告警台、故障台、排班、升级、路由、通知、状态页、复盘、AI 研判、权限模型等业务流程调整；
  - 商业文案、表单设计、深浅主题、抽屉/弹窗/分页/筛选器交互范式决策。
- **无需触发**：
  - 根因明确的 Bug 修复、测试补齐、执行明确指令（如 `git commit`、按已确认方案编码）。

## 2. 分业务域标杆对标清单

检索时优先对照以下成熟商业产品（按相关性挑 2–3 个）：

| BubuSentry 业务域 | 核心标杆产品 | 重点观察维度 |
| --- | --- | --- |
| 实时告警台 / 降噪 / 路由 / 静默 / 抑制 | **PagerDuty、Flashduty、Datadog Event Management、Grafana Alerting** | 高密告警流布局、标签多选过滤、分组/归并、静默与维护窗口、决策追溯可解释性 |
| 故障协同 / 战情室 / 时间线 / 复盘 / AI Triage | **Incident.io、Rootly、FireHydrant、PagerDuty Incident Workflows** | 抽屉 vs 详情页导航、IM 战情室指令与回执、时间线编辑审计、AI 只读研判证据呈现 |
| On-Call 排班 / 覆盖 / 升级策略 / 服务日历 | **PagerDuty、Grafana OnCall、Incident.io On-Call、Opsgenie** | 轮班层可视化、临时替班/覆盖、升级阶梯与重复周期、个人值班视图 |
| 状态页 / 订阅 / 脱敏公告 | **Atlassian Statuspage、Better Stack、Instatus** | 组件影响级别、内部故障转脱敏公告、订阅者送达追踪、访问控制 |
| 响应自动化 / 工作流 / OpenPlatform / Webhook | **PagerDuty Workflows、Linear Automations、GitHub Actions** | 触发条件、动作排序、Dry-Run 预览、执行明细、API Key 权限范围 |
| 控制台信息架构 / 抽屉 / 表单 / 商业文案 / 设计系统 | **Linear、Stripe Dashboard、Vercel、GitHub** | 聚焦抽屉 + 快捷键、表头/筛选条密度、极简中性 `placeholder`、帮助文案位置、深浅主题对比度 |

## 3. 调研执行步骤

1. **先查再说**：使用 `search_web` 检索 2–3 个对应标杆产品的官方文档、设计博客或变更日志（例如 `"PagerDuty alert detail drawer keyboard navigation"`、`"Incident.io alert grouping routing preview"`、`"Linear filter chip drawer UX"`）。
2. **明确证据口径**：
   - 有查到的官方文档或页面，简述其具体机制；
   - 网络受限或未查到一手细节时，明确标注「基于既有行业经验归纳」，严禁编造产品功能或虚假引用。
3. **对照 BubuSentry 产品边界过滤（防盲抄）**：
   - 严守 `AGENTS.md`：配置权归用户、零硬编码业务规则、无可选依赖时核心链路可用、AI 只读调查不越权写；
   - **明确不抄**：通用 Ontology、全量 CMDB、监控指标采集、通用 ITSM 工单系统、低代码编排引擎、通用 Agent 开发平台。

## 4. 固定三段式回复模板

向用户汇报需求分析时，保持简洁直给，固定包含以下三部分：

1. **业内主流做法**：列出 2–3 个标杆产品的具体处理方式及核心差异（标注实查 vs 经验）。
2. **结合 BubuSentry 的推荐方案**：给出最适配本项目的方案（如有 2 种明显路线，给清晰对比并标出推荐项），说明为什么采纳、哪些刻意不照搬。
3. **取舍与潜在坑点**：点出配置化/权限/国际化/维护成本与常见交互陷阱，等待用户拍板后再写 Sprint 或改代码。
