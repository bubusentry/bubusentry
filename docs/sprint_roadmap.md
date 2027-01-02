# BubuSentry（布布哨兵）Sprint 演进路线图（Sprint 1～21）

> 2026-12-31 更新 · 唯一活跃迭代路线图与验收清单。
>
> 历史多轮代码审查与阶段复审过程记录已收敛归档至 Git 历史，所有有效契约均已沉淀为自动化测试与架构门禁。当前版本能否发布按 [AGENTS.md](../AGENTS.md) 和目标环境实测结果判定。

---

## 一、已完成里程碑（Sprint 1 ~ Sprint 7 + 全量 QA 验收打磨）

- **Sprint 1**：`dvadmin3` 控制面裁剪、多协作空间 RBAC、多源接入与 JMESPath/正则映射、在线 Dry-Run 调试器
- **Sprint 2**：异步去重流水线（Redis 锁）、双库倒排标签索引、HTTP/静态表富化、静默规则、实时告警台（SSE + 三栏工作台）
- **Sprint 3**：聚合路由与故障生命周期、On-Call 排班/替班、多级升级、统一通知通道插件底座 + 企微智能机器人长连接双向交互
- **Sprint 4**：运营分析看板（`/home`）、根因抑制规则（`InhibitRule`）、故障 Snooze/Wake/Unack/Reopen/合并/手动建单、历史数据分批清理、全站标准组件
- **Sprint 5**：服务日历与升级循环重呼、前置丢弃规则（`DropRule`）、独立通知模板中心、RBAC 部门/角色联动授权、开放集成中心（Scoped AK + 插件化出站连接器 + 投递重放）、静默到期自动解封、三端插件化体系（支持 `entry_points` 与离线目录热挂载）
- **Sprint 6**：变更事件（`ChangeEvent` + CI/CD `changes:write` AK 幂等上报 + 故障变更关联）、结构化故障复盘（Markdown 导出）与改进项（Action Items）闭环、本地历史相似故障推荐、品牌去 `dvadmin` 化、实时告警来源与时间范围筛选
- **Sprint 7（✅ 已完成）**：
  - 第四条插件链路 `alerthub.ai_plugins`（`openai_compatible` / `anthropic` / `dify_workflow` / `custom_http_agent`）+ 多模型实例 CRUD + 主备降级路由
  - 5 层可配置上下文（L1 原始报文 / L2 同域并发 / L3 变更与相似复盘 / L4 排查手册 `Runbook`）+ 出站正则脱敏 + 可选自动研判配额护栏
  - 实时告警 ↔ 故障单双向共享持久化研判、Markdown 富文本解析、跨端同步采纳 & 复盘自动引用、独立左侧目录「AI 智能研判」（研判记录与采纳库 / Runbook / 模型与研判策略）
  - 开放集成「统一出站投递审计」（生态连接器 + AI 模型外呼脱敏凭证）
  - AI 统一风格建议工单标题（可配命名规范 + 一键/自动应用）、故障单手动编辑标题/描述、研判报告双击修订留痕
  - 故障台 → 实时告警台精准定位跳转、实时告警台 **按任意 Tag / 主机 / 来源分组折叠视图 + 多选/整组一键合并建单 & 批量并入故障（P0）**
- **全量 QA 验收收口（✅ 已完成）**：
  - 实时告警台多选批量处置（处理 / 观察 / 忽略 / 手动关闭 / 重开）双入口贯通与事务 API
  - 全站工作空间角色 UI 权限与双击编辑细粒度门控、嵌套对象鉴权与标签实时同步修复
  - 抑制源恢复自动解封、全站统一 `MarkdownEditor`（移除 WangEditor）、故障时间线编辑、On-Call 7x24/加权排班与通知模板 Markdown 预览

---

## 二、Sprint 8：企业级组织与身份源同步 + 多方式登录 + 复盘督办闭环（✅ 已完成）

> 目标：彻底替代“个人手工填 IM UserID”的低效模式，建成**第五条插件链路（`alerthub.identity_plugins`）**，打通 **企业通讯录/组织架构自动同步 → 手机号/IM SSO/验证码多方式登录 → RBAC 部门自动授权 → On-Call/通知/复盘多级督办全员精准触达** 闭环。

### 8.1 插件化组织架构与身份源同步（`apps/identity/` · `alerthub.identity_plugins`）
- **插件体系与首批内置同步源**（与入站/通知/出站/AI 四条插件链路完全一致，支持 `entry_points` 与 `ALERTHUB_IDENTITY_PLUGINS_DIR` 热挂载）：
  - **企业微信（`wecom_directory`）**：基于 `corpid` + `corpsecret` 拉取部门树与成员，自动绑定 `wecom_userid`；
  - **飞书（`feishu_directory`）**：基于 `app_id` + `app_secret` 拉取部门树与成员，自动绑定 `feishu_userid`（`open_id` / `user_id`）；
  - **钉钉（`dingtalk_directory`）**：基于 `app_key` + `app_secret` 拉取部门树与成员，自动绑定 `dingtalk_userid`；
  - **通用 HTTP 目录（`generic_http_directory`）** 与 **LDAP/AD（`ldap_directory`）**（可选配置，支撑政企私有化）。
- **无侵入同步至现有组织模型**：
  - 通过 `ExternalDeptMapping` 与 `ExternalUserMapping` 记录外部主键映射，将部门树同步至 `dvadmin.system.Dept`（保留本地手工部门不被误删），将员工同步至 `dvadmin.system.Users`（可配匹配合并优先级：`external_uid -> mobile -> email`），并**自动写入 `UserNotificationProfile`**（企微/飞书/钉钉 UserID）。
  - **Dry-Run 同步预览 + 定时增量同步 + 审计日志**：支持先预览 Diff（新增/更新/待停用部门与员工清单）再执行，支持 Celery 定时自动同步与每次同步详细日志回看。
  - **离职策略可配置（零硬编码）**：同步源移出员工时，由管理员自主选择「自动停用账号 (`is_active=False`)」或「仅标记待确认不自动停用」，严禁物理删号破坏历史审计。
  - **自然联动已有 RBAC 部门授权**：同步进对应部门的新人自动获得该部门绑定的空间权限与值班/告警触达能力，离职自动收回。
- **收敛原「个人 IM UserID 绑定」**：
  - 底层表 `UserNotificationProfile` 保留作为统一身份索引；
  - 移除通知中心里突兀的“个人手工填 UserID”入口，改为引导至「系统管理 → 组织与身份源同步」；
  - 在「系统管理 → 用户管理」展示每个员工已同步绑定的企微/飞书/钉钉徽标与来源，并允许管理员对极少数例外做手工覆盖或解绑。

### 8.2 企业多方式登录体验（全由系统登录策略按需开关）
- **账号 / 手机号 / 邮箱通用密码登录**：登录接口支持任意唯一标识（`username` / `mobile` / `email`）登录，同步进来的员工直接输手机号即可登录，无需记忆英文账号。
- **企微 / 飞书 / 钉钉 OAuth2 扫码一键 SSO 登录**：
  - 登录页根据已启用的身份源动态渲染「企业微信 / 飞书 / 钉钉」一键登录按钮；
  - 回调验签换取外部 `userid / open_id`，精准匹配已同步用户签发 JWT；可选开启 **JIT 首次登录自动建档并绑定**。
- **手机号 + 验证码免密登录（零短信成本可用）**：
  - 支持通过已配置的企微 / 飞书 / 钉钉自建应用（及后续短信插件）向该手机号对应的员工直接推送 6 位一次性登录验证码（Redis TTL + 频控防刷）。

### 8.3 故障复盘改进项智能闭环（一键提炼 + 多级督办链 + IM 分级催办，ENH-005）
- **复盘抽屉「一键提炼建议改进项」 & 统一多模型复盘草稿**：
  - 将复盘抽屉「AI 辅助复盘」统一接入新版多模型 `AiProvider`（`postmortem_draft` 场景，支持主备降级与出站脱敏）；
  - 新增「一键生成建议改进项」：基于根因、关联变更与经验教训输出结构化建议清单（无 AI 时支持按根因分类/正文 `- [ ]` 兜底提取），弹出预览勾选框供确认/微调负责人与截止日期后一键批量落库。
- **多级责任人与升级督办链**：
  - `PostmortemActionItem` 在保留主执行人（L1 研发）基础上，新增可配置的多级督办链（L2 研发组长 → L3 部门主管/SRE 负责人，支持继承空间默认督办链或单条覆盖，直接受益于 8.1 同步的全员组织架构与 IM 身份）。
- **空间可配置的 IM 通知与逾期分级催办（零硬编码，默认关闭）**：
  - 复用现有 `NotificationChannel` 与 `NotificationTemplate`，由管理员在空间策略自主配置：指派通知、到期前 `N` 天提醒 L1、逾期升级阶梯（按 P0/P1 与 P2/P3 差异化设置）、工作日定时巡检（Celery Beat + 防重冷却 `last_reminded_at`）及界面「立即催办」手动触发。

---

## 三、Sprint 9：插件化 CMDB 资产同步富化（P1）+ 可控 SRE Agent Harness & MCP（✅ 已完成）

> 目标：横向打通企业级 **CMDB 资产同步富化（P1）** 与 **可控多步 Agent Harness / MCP 工具生态**，让“跨源按 CMDB 字段自动聚合”与“AI 自主查数”双轮落地。

### 9.1 插件化外部 CMDB 资产同步与字段映射富化（P1）
- **CMDB 同步连接器插件体系（`alerthub.cmdb_plugins`）**：
  - 首批内置：`generic_http_cmdb`（通用 JSON/REST CMDB 接口，支持分页与 JMESPath 字段映射）、`blueking_cmdb`（蓝鲸 CMDB）、`netbox`（NetBox DCIM/IPAM）、`veops_cmdb`（开源 VeOps）。
  - 严格采用 **Celery 定时增量同步到本地 `Asset` 资产表** 的离线缓存架构（绝不在告警入库热路径同步阻塞调用外部 CMDB）。
- **可视化字段映射与聚合联动**：
  - 用户在「告警治理 → 标签与资产富化」自由配置匹配主键（`host / ip / instance / hostname`）与要回填的 CMDB 标签（如 `cmdb_app` / `cmdb_biz` / `cmdb_owner` / `cmdb_rack` / `cmdb_cluster`）。
  - 富化后的 CMDB 标签**零改造直接驱动**：聚合路由 `group_by_keys`（如按机架/业务线跨监控源自动聚合成单）、静默/抑制、实时告警台按 CMDB 标签分组视图、以及 AI 研判 L1/L2 上下文。

### 9.2 可控多步 SRE Agent Harness 与 MCP Server 挂载
- **可控多步 Agent Harness 循环引擎**：基于 Tool Calling 实现有界调查循环（`max_steps` / 超时 / Token 预算 / 严格只读白名单），内置只读调查工具集，前端可视化展示 Step-by-Step 工具调用轨迹（Trace）。
- **外部只读工具与 MCP Server 挂载**：支持配置外部 MCP Server（SSE / Streamable HTTP，如 Prometheus / Loki / K8s / CMDB MCP）与自定义只读 HTTP 工具，支持工具自动发现、只读白名单治理与单工具 Dry-Run。
- **研判评测与反馈闭环**：基于 👍/👎 反馈统计 AI 采纳率、耗时与 Token 消耗看板。

- **架构与安全收口（✅ 已完成）**：
  - 全项目 P0/P1/P2 代码审计修复（IM 身份绑定防越权、历史清理按空间隔离、`OWNER` 角色不可越级、跨空间外键统一校验 `validate_workspace_fk_fields`、嵌套 `headers` 加密脱敏与留空保活、统一外链解析 `url_utils.py` 零硬编码 `localhost`、手动/Celery 共享重试上下文、前端长耗时接口超时适配）
  - [AGENTS.md](../AGENTS.md) 扩展至 10 条工程与产品铁律
  - 侧边栏重构为「集成中心」统一生态架构（集成总览 + 独立 CMDB 资产同步页 + 独立 AI 模型与 MCP 工具页），抽离全站统一 `<PluginCatalogCard />` 标准组件

---

## 四、Sprint 10：企业级双库实战（PG 15 / MySQL 8.0）+ 生产容器化与私有化交付底座（✅ 已完成）

> 目标：彻底告别开发态裸 SQLite 掩盖风险，完成 **PostgreSQL 15 + MySQL 8.0 真实双库全量迁移与测试验收**、平台自监控与健康探针、生产级容器编排（含长连接网关与 6 类插件热挂载）及高并发写入压测基线，让 AlertHub 具备开箱即用的商业私有化交付能力。

### 10.1 PostgreSQL 15 & MySQL 8.0 双库全量实测与兼容性清零
- **双库从 `0001` 全量迁移 + 全套 `pytest` 实测**：在真实 Docker `postgres:15-alpine` 与 `mysql:8.0` 容器上分别跑通全量 migration 与全部 104+ 自动化测试用例，彻底扫清 MySQL `utf8mb4` 索引长度/严格模式、PostgreSQL 强类型与 `DISTINCT/ORDER BY`、SQLite 写锁回退等差异坑。
- **双库测试与本地切换体验**：改造 `application/settings/test.py` 与本地启动脚本，支持通过环境变量一键在 PostgreSQL 15 / MySQL 8.0 / SQLite 间切换运行测试或本地开发。
- **生产一键初始化命令（`bootstrap_alerthub`）**：提供幂等 CLI 初始化菜单、RBAC 默认角色与可选超管账号（凭证走环境变量，零硬编码）。

### 10.2 平台健康探针与 Prometheus 自监控（`/healthz` & `/metrics`）
- **`/healthz` 存活与就绪探针**：实时探测数据库连通性与 Redis 连通性，返回结构化 JSON（供 K8s / Docker Healthcheck / 负载均衡调用）。
- **`/metrics` Prometheus 自监控端点**：暴露告警活跃数、故障单状态分布、通知发送成功/失败数、AI 研判调用次数/耗时、CMDB 资产同步数与出站投递统计（支持可选 `ALERTHUB_METRICS_TOKEN` 鉴权），并附带开箱即用的 Grafana Dashboard JSON（`deploy/grafana/alerthub-overview.json`）。

### 10.3 生产级容器编排、Nginx SSE 反代与私有化交付手册
- **完整 `docker-compose.yml`**：覆盖 `postgres` / `mysql` 双 Profile、`redis:7-alpine`、`backend`（ASGI Uvicorn）、`celery-worker`、`celery-beat`、`im-gateway`（`run_im_gateway` 常驻进程）、`web`（Nginx 静态构建 + API/SSE 反向代理 `proxy_buffering off`），统一挂载 6 类插件外挂目录（`./backend/plugins:/app/plugins`）与 `.env.example`。
- **Webhook 高并发压测脚本 & 私有化交付手册**：提供可复现压测脚本（`scripts/loadtest_ingest.py`）与完整部署运维文档 [docs/deployment.md](./deployment.md)（含域名/HTTPS/SSO 回调配置、环境变量清单、备份恢复与双库切换指南）。

---

## 五、Sprint 11：事件降噪进阶（周期维护 / 心跳监控 / 抖动保护 / 拓扑聚合）✅ 已完成

> 状态：**已完成**（含全量后端引擎/迁移/API/Celery Beat 定时任务 + 前端控制台界面 + 端到端自动化测试）。
> 目标：在真双库底座上补齐企业实战中最常见的四大降噪与防漏报缺口，从“静态规则好用”升级为“防漏报、防抖动刷屏、跨服务自动收敛”。

### 11.1 周期性静默与计划维护窗口（Recurring Silence & Maintenance Windows）
- 在现有 `SilenceRule` 基础上扩展调度模式：支持 **单次时间段** 与 **周期性维护窗口**（每周固定星期+时段 / 每月固定日 / Cron 表达式 + 时区），前端提供「未来 5 次生效时段」实时预览。
- 支持标记为「计划维护窗口」，为 Sprint 12 状态页维护预告一键联动预留结构字段。

### 11.2 心跳监控 / 死信检测（Heartbeat / Dead Man's Switch）
- 新增独立心跳监测器模型与 Ping 接入端点（如 Prometheus Watchdog / Zabbix / 定时备份脚本每 `N` 分钟请求一次），支持空间隔离与独立 Token 鉴权。
- Celery Beat 周期巡检超时未 Ping 的心跳源，自动合成可配置级别的告警进入 AlertHub 标准流水线（支持富化、路由、值班升级与通知），恢复心跳后自动恢复关闭。

### 11.3 告警抖动保护（Flapping Detection）
- 支持按空间/路由策略可配置抖动判定参数（`window_minutes` 分钟内触发/恢复翻转 ≥ `threshold` 次判定为抖动态，零硬编码，默认关闭）。
- 进入抖动态的告警在告警台高亮「抖动」徽标并抑制重复建单与重复通知刷屏，持续稳定超过静默冷却期后自动解除抖动标记。

### 11.4 轻量级多业务线依赖拓扑与拓扑关联聚合（P2）
- **多业务线独立视图 + 跨业务共享枢纽**：支持按业务条线建多张独立拓扑（如收单核心链路、商户平台链路、清结算中台），自动识别跨多条业务线的共享枢纽节点，并提供「跨业务全局融合视图」与从 CMDB 资产一键推导。
- **拓扑窗口关联聚合与根因标注**：路由规则按需开启（可限定单业务拓扑或跨业务融合拓扑），时间窗内 1~3 跳内连通的并发告警自动收敛进同一故障单，高亮疑似根因上游与波及业务线，并同步注入 AI 研判上下文。
- **架构边界约定**：AlertHub 定位为**拓扑消费者**，不做底层资产/链路采集。通过集成中心消费外部 APM 或 CMDB 的关系数据。V1.1 解除拓扑与事件编排共用 Vue Flow 的要求，依赖图按分析场景独立选型。

---

## 六、Sprint 12：商业级状态页（Status Page）+ 全渠道强叫醒与 ChatOps 作战室 ✅ 已完成

> 状态：**已完成**（含商业级状态页后端/公开页/管理台、飞书 WS / 钉钉 Stream / 短信 / 语音外呼 DTMF 插件、个人通知偏好与免打扰、故障专属作战室与 ChatOps 指令闭环及全量自动化测试）。
> 目标：对标 **Flashduty（`status.deepseek.com`）/ Incident.io / PagerDuty**，打通“对外/对内透明通报 + 凌晨强叫醒 + 群内作战协同”最后一公里。

### 12.1 商业级状态页（Status Page · 支持公开 / 密码 / 内网三种访问模式）
- **多状态页与权限隔离**：单个协作空间可创建多个状态页（对外公开页 / 内部业务与客服页 / 大客户专属页），支持自由配置访问权限（**公开免登录** / **访问密码** / **仅系统登录用户可见**）、自定义品牌标题、Logo 与页脚说明。
- **业务组件树与 90 天可用率色条**：支持配置面向业务/用户的服务组件目录（`正常运行 / 性能降级 / 部分中断 / 严重故障 / 计划维护`），自动统计并展示 **90 天可用率柱状图（90-day Uptime Bars）**，提供独立纯净免侧边栏页面 `/status/:slug` 及 RSS / Webhook 订阅推送。
- **内外严格隔离的通报流 + AI 一键脱敏润色**：严禁直接暴露内部故障单技术细节；值班人在内部故障详情点击「发布状态页通报」时，勾选受影响组件并填写对外公告（支持一键调用已配置 AI 模型将内部技术时间线自动脱敏改写为得体的对外人话通报），按 `调查中 → 已定位 → 观察中 → 已恢复` 滚动播报；支持与 11.1 计划维护窗口一键联动挂出维护预告。

### 12.2 全渠道强叫醒与个人通知偏好
- **飞书 WebSocket (`feishu_ws`) & 钉钉 Stream (`dingtalk_stream`)** 长连接双向交互卡片插件（复用 `run_im_gateway`，支持在群内直接点击认领/解决/查看研判）。
- **短信（SMS）与语音电话外呼（Voice Call）通知插件**（阿里云 / 腾讯云，升级阶梯按级强叫醒并支持语音按键认领，同时复用为手机号登录短信验证码通道）。
- **个人通知偏好与免打扰策略**：允许值班人按故障级别（P0~P4）自定义触达通道优先级与非值班时段免打扰规则。

### 12.3 故障专属作战室（War Room / ChatOps 协同闭环）
- 支持在路由/故障策略中按级别（如 P0/P1）按需启用「自动拉起企微 / 飞书 / 钉钉故障作战群」，自动拉入当班负责人与关联团队。
- 群内 `@机器人` 支持快捷认领、更新故障状态、将关键消息沉淀进故障审计时间线，解决后自动推送复盘入口并提示归档。

---

## 七、Sprint 13：可视化事件编排 + SLA 治理周报 + OpenAPI 商业化与 MCP Server（V1.0 GA 总验收）✅ 已完成

> 状态：**已完成**（含 Vue Flow 可视化事件编排工作流引擎与在线 Dry-Run、P0~P4 SLA 达标度量与 CSV 导出、周期治理周报/月报订阅推送、AK 级限流与调用审计统计、以及对外标准 AlertHub MCP Server Streamable HTTP 端点）。
> 目标：完善中大型企业自动化编排、管理层治理度量与 OpenAPI / AI Agent 开发者接入体验，完成 V1.0 GA 商业发布总验收。

### 13.1 可视化事件编排工作流（Event Orchestration & Workflow · Vue Flow）
- 基于 **Vue Flow** 统一可视化编排画布（同时可选复用于业务拓扑拖拽编辑与 DeepFlow/SkyWalking/CMDB 拓扑同步插件），提供「事件触发器（告警入库 / 故障建单 / 认领 / 解决 / 升级） → 条件匹配（复用 `<MatcherEditor />`） → 多步串联动作（修改标签/级别、调用出站连接器建 Jira/触发 CI、拉起作战群、触发 AI 研判、生成状态页通报草稿）」编排引擎，配套执行审计日志与在线 Dry-Run。

### 13.2 SLA 达标度量与定时订阅周报 / 月报
- **SLA 目标阈值配置**：支持按空间自定义 P0~P4 各级别 MTTA / MTTR 目标阈值，在看板展示 SLA 达标率红绿灯与按团队/服务维度排行，支持 CSV / Excel 报表导出。
- **周期治理报告自动推送**：支持配置 Celery Beat 定时周报 / 月报订阅任务，自动向指定企微 / 飞书 / 钉钉群或邮箱发送《周期故障、SLA 与噪音治理报告》（汇总故障数、SLA 达标率、Top 噪音源与未闭环复盘改进项）。

### 13.3 商业级 OpenAPI 增强与对外 AlertHub MCP Server
- **AK 级可配置速率限制（Rate Limiting）**：每个 `WorkspaceApiKey` 支持自定义每分钟限流配额与突发上限（基于 Redis 滑动窗口，超限返回标准 `429` + `Retry-After` + `X-Request-Id`）。
- **API Key 调用统计与审计日志**：记录每把密钥的接口调用频次、热门端点、4xx/429 异常明细，并在控制台开放集成页提供可视化的 AK 调用统计与一键复制 cURL / Python 示例。
- **对外暴露标准 AlertHub MCP Server（Streamable HTTP）**：提供 `/api/v1/openplatform/mcp/` 端点，直接复用现有 Workspace AK 鉴权与细粒度 Scope，让 SRE 在 Cursor / Claude Code / Antigravity 等 AI 客户端中直接自然语言查询活跃故障、查看当前值班人、认领/解决故障、写入时间线与生成状态页通报草稿。

---

## 八、V1.1 核心体验与可靠性深化

值班人员需要知道一条告警为什么出现、归到了哪张故障单、谁应该收到通知、谁实际响应了。优先把这些答案做准确。沿用现有菜单和业务模块，新增能力须说明能改善哪个用户结果。保留现有 OpenAPI、插件和 MCP 接入，暂停扩大工具链。

> **研发与测试分工约定**：`main` 主干聚焦功能开发、架构收敛与自动化单测回归；**多库空库迁移、真实 Redis / Celery 独立进程、故障注入、浏览器端到端、容量与备份恢复、样本基准评测等纯测试验收事项统一归口至独立测试分支（fork）执行**（详见 [第十节](#十独立测试分支fork专项验收清单)）。

### Sprint 14 · 响应自动化与配置归属 ✅ 已完成

> 状态：**功能开发已完成**（提交 `d7a336c`、`5a1c6bd`；实机/容器/浏览器验收已移交独立测试分支）。

- **S14-01**：统一自动研判入口 `request_auto_diagnosis()`，补齐触发来源审计、跨进程并发占额锁、空间配额与冷却时间控制。
- **S14-02**：用「事件 → 条件 → 显式有序动作步骤（`steps_json`）」编辑器替换原 Vue Flow 工作流画布并卸载 `@vue-flow/*`，保留执行审计、延迟提交与异常恢复机制。
- **S14-03**：加固多入口触发归属与幂等性（`reassign_incident` 幂等保护、`create_incident_warroom` 指纹锁防重、工作流冲突检测接口 `/api/v1/workflows/check-conflicts/`）。
- **S14-04**：提取预览与实时路由共享的 `resolve_incident_grouping_target()`，新增 `POST /api/v1/routing-rules/preview/` 并在 Dry-Run 抽屉明确区分规则初选对象与拓扑归并后的实际负责人。

### Sprint 15 · 降噪准确性与路由解释 ✅ 已完成

> 状态：**功能开发已完成**（提交 `294e653`；实机多库/浏览器验收已移交独立测试分支）。

- **S15-01**：新增告警全链路只读决策追踪（`GET /api/v1/alerts/{id}/decision-trace/` 与告警详情「决策链路」标签页），串联接入标准化、标签富化、静默维护、根因抑制、去重抖动、路由归并、值班触达 7 个阶段，显式标注证据级别（`recorded` / `inferred` / `missing`），直接定位未建单、未通知及恢复后重新路由原因。
- **S15-02**：`RoutingRule` 新增显式可配置的跨路由/跨团队拓扑策略 `topology_cross_team_policy`（`merge_keep_owner` / `link_only` 双向互链 / `merge_notify_both` 并入并协同通知）；预览接口与 Dry-Run 展示拓扑候选故障、策略动作与结构化 `notification_impact`。
- **S15-03**：新增历史告警无副作用回放对比（`POST /api/v1/routing-rules/replay/` 与路由页回放抽屉），支持未保存草稿规则 What-If 对比，覆盖静默到期、抑制解除、抖动样本与基线未路由，输出建单数、跨团队误并风险、未路由漏报与预计通知次数多维差值。

### Sprint 16 · 品牌重塑「BubuSentry / 布布哨兵」与彻底去 dvadmin / alerthub 化 ✅ 已完成

> 状态：**功能开发已完成**（品牌视觉资产落位、前端依赖与死代码清理、后端 `core` 与 `bubu_*` 重构及全仓命名统一已完成，239 项后端回归 + 前端行为测试 + Vite 生产构建 + 全新空库迁移初始化全部通过；全页面实机巡检 `QA-S16-BRAND` 移交 fork 测试分支）。

- **S16-01 · 品牌视觉资产与设计令牌全站落位**
  - 集成 `bubusentry-brand-assets-v2.zip` 全部 17 项美术与设计资产至 `web/public/icons/`、`web/src/assets/brand/` 与全局主题样式（引入 `brand-tokens.css`：`Sentry Navy #1B2A4A`、`Alert Orange #FF6B35`、`Signal Cyan #00B4D8`、`Warning Amber #F59E0B`）。
  - 升级 `web/index.html`（标题、Meta 描述、`favicon.ico` / `16x16` / `32x32` / `apple-touch-icon`）、侧边栏 Logo 组件（展开态按浅/深主题展示 `header-logo-light.png` / `header-logo-dark.png`，折叠态展示 `logo-mark-circle.png`，同时保留 `SystemConfig` 自定义 Logo 覆盖能力）、登录页（`logo-vertical-full.png`、版权与副标题）与公开状态页默认品牌文案。
- **S16-02 · 前端彻底去 `dvadmin` 与 `alerthub` 化（消除控制台残留日志）**
  - 卸载冗余依赖 `@great-dream/dvadmin3-celery-web`，移除 `web/src/views/plugins/index.ts` 中扫描 `node_modules/@great-dream` 的遗留插件加载逻辑，彻底消除浏览器 Console 的 `dvadmin3-celery-web插件下无index.ts` 与 `已发现插件` 刷屏日志。
  - 清理 `web/src/utils/baseUrl.ts`、`web/src/components/fileSelector/index.vue`、`web/src/views/system/login/api.ts`、`web/src/utils/other.ts`、`web/src/assets/iconfont/iconfont.json` 中的 `dvadmin3-tenants-web`、`dvadmin3_social_oauth2` 等死分支与旧文案。
  - 统一前端命名：`web/package.json`（`bubusentry-web`）、路由与目录/API 模块/主题文件（`alerthub` → `bubusentry`）、本地存储键（`alerthub_active_workspace_id` → `bubusentry_active_workspace_id`）及全部页面默认标题与提示文案。
- **S16-03 · 后端、协议头、环境变量与部署配置彻底去 `dvadmin` / `alerthub` 化**
  - 后端控制面底座重命名与重构：`backend/dvadmin/` → `backend/core/`（同步更新 `INSTALLED_APPS`、中间件、认证后端、分页/过滤/异常处理器、URL、模型导入与迁移），`TABLE_PREFIX` 默认前缀由 `dvadmin_` 改为 `bubu_`（空库全量迁移一次到位）。
  - 统一全链路产品标识与配置契约：
    - 环境变量：`ALERTHUB_*` → `BUBUSENTRY_*`（`BUBUSENTRY_WEB_BASE_URL`、`BUBUSENTRY_INGEST_BASE_URL`、`BUBUSENTRY_SECRET_ENCRYPTION_KEY`、`BUBUSENTRY_METRICS_TOKEN`、`BUBUSENTRY_READINESS_MAX_PENDING_AGE_SECONDS` 等）。
    - HTTP 协议头与 User-Agent：`X-AlertHub-Token` / `X-AlertHub-Signature` / `X-AlertHub-Api-Key` → `X-BubuSentry-Token` / `X-BubuSentry-Signature` / `X-BubuSentry-Api-Key`，Webhook/IM 请求头标识统一为 `BubuSentry`。
    - Celery 队列与 Beat 任务名：`alerthub.*` → `bubusentry.*`；管理命令 `bootstrap_alerthub` → `bootstrap_bubusentry`；默认数据库名/用户名 `alerthub` → `bubusentry`。
    - 业务文案与对外接口：OpenAPI 标题（`BubuSentry API`）、MCP Server 标识（`BubuSentry MCP Server`）、IM 通知卡片/作战室机器人/复盘导出/SLA 治理报告/状态页/SystemConfig 默认值、`docker-compose.yml`、`Dockerfile`、`.env.example`、`AGENTS.md` 与文档同步切换，并全量更新自动化测试通过。

### Sprint 17 · 触达可靠性与状态语义 ✅ 已完成

> 状态：**功能开发已完成**（固定时间点排班/替班/日历/免打扰/升级模拟预览、人工转派并发 `escalation_epoch` 护栏、通知投递证据状态模型与人工核对工作台已上线；多库/容器/故障注入实机验收移交 fork 测试分支 `QA-S17-ENV` / `QA-S17-FAULT`）。

- **S17-01 · 值班/日历/免打扰时间模拟预览与并发状态防过期**
  - 提供按**指定固定时间点**模拟评估「排班 + 替班 + 服务日历 + 个人免打扰 + 升级阶梯」的只读预览接口与界面面板，直观展示每个升级阶梯的实际命中人、跳过原因（如免打扰/未绑定通道/日历不匹配）与触达渠道。
  - 加固故障恢复、认领、转派与异步超时升级并发时的状态护栏（基于 `escalation_epoch` / 状态版本二次校验），确保任务领取后、发送前若故障状态已变更，一律中止发送并记录显式跳过审计，杜绝按过期状态继续触达。
- **S17-02 · 投递证据四态模型与人工核对工作台**
  - 统一通知投递（`NotificationLog`）与出站投递（`OutboundDelivery`）的可观测状态语义，严格区分 **已提交/外部受理（`accepted`）**、**确认送达（`delivered`）**、**失败（`failed`）** 与 **结果未知（`unknown`）**，仅展示有证据支持的状态，不把入队成功伪装为送达成功。
  - 补齐控制台投递审计筛选与人工核对交互（查看外部响应证据、手动标记核对结论或安全重试），保证重试复用同一上下文与幂等键。

### Sprint 17.1 · 通知插件架构收敛与扩展性治理 ✅ 已完成

> 状态：**功能与契约治理已完成**（依据 `AGENTS.md` 第 11 条完成全仓 11 个内置插件及所有调用方收敛，由 `tests/test_sprint17_1_plugin_contract_and_extensibility.py` 持续守护；实机 IM 联调与多库容器验证移交 fork 测试分支）。

- **S17.1-01 · 插件能力自治、统一入站授权与全仓去厂商特判**
  - 扩展 `ChannelPluginManifest` 与 `BaseChannelPlugin` 统一契约（`describe_manifest`、`validate_config`、`create_warroom_group`、`build_delivery_snapshot`、`restore_retry_delivery`、`deliver`、`send_direct_email`、`parse_http_callback`、`format_http_callback_response`）。
  - `callback_urls.py` 动态分派至 `PluginCallbackView`，HTTP 回调与企微/飞书/钉钉长连接全部汇聚至单一领域执行入口 `execute_inbound_intent`；语音 DTMF 未配 Token 403 禁用并强制校验真实外呼证据（不匹配未拨打候选人）、唯一活跃账号与空间 `MEMBER` 权限。
  - 清空 `warroom.py`、`dispatcher.py`、`analytics/sla.py`、`statuspage/{services,views}.py`、`identity/{sync_engine,auth_views,plugins/generic_http}.py` 与前端业务页面的厂商硬编码；短信/语音可注册 Provider 适配器动态生成选项并在保存与运行时双拒绝未知供应商；作战室建群失败停止外发、前后端支持同渠道显式恢复且改绑清旧 `join_url`。
- **S17.1-02 · 公共层权威身份原子撤销、实际目标与身份快照锁及 O(1) 查询治理**
  - **权威外部身份（WR-01）**：新增 `UserExternalIdentity` 权威表（迁移 `0007`）与统一写服务 `sync_user_external_identities`，个人/管理/目录同步/SSO 全量共享，`DELETE /profiles/{pk}/` 原子撤销权威绑定，资料与用户列表补齐预取与批量缓存使总查询次数严格 O(1)。
  - **引擎默认 Fail-Closed 重试、单一冻结投递计划与统一重试资格治理（WR-07）**：全部内置插件在首发前一次批量冻结最终目标并区分 `addressing_mode` 与实际贡献目标的 `recipient_user_ids`，`deliver()` 仅消费冻结目标（移除用户名猜测、短信/语音通过 `_pinned_actual_mobiles` 保证单次 `resolve_targets` 解析）；公共引擎按 `governance_users` 统一批量复核账号有效性、跨代不可变外部身份（`_retry_origin`）及个人偏好/免打扰（停用三路拒绝、免打扰明确跳过零外发，且不误拦未选中候选人/固定群/渠道默认目标）；按原序恢复候选人并锁定短信/语音同供应商有效配置指纹。
  - **公共层全链路脱敏（WR-05）**：`apps/common/secrets.py` 覆盖 URL 凭证、Bearer 与插件敏感字段，全链路脱敏。
- **S17.1-03 · 能力驱动传输层共享契约测试与 `SlackLikeTestPlugin` 零侵入扩展性验收**
  - `tests/test_sprint17_1_plugin_contract_and_extensibility.py` 仅模拟外部 HTTP/SMTP/WS 传输，按能力自动遍历全部 11 内置插件 + 测试插件（`MockIMPlugin` / `SampleMinimalPlugin` / `SampleIdentityPlugin` / `SlackLikeTestPlugin` / `ContractCbPlugin`），端到端验证插件与动态供应商发现、身份同步与撤销、加密 CRUD、建群、全注册 `http_callback` 验签与授权、三路重试目标与正文保真、总查询 O(1) 断言及 12 文件静态架构护栏。

### Sprint 18 · AI 研判质量与证据边界 ✅ 已完成

> 状态：**功能开发已完成**（结构化三段式证据报告、服务端 O(1) 跨空间隔离引用核验、Agent 降级工具暴露、研判引用核验率与 14 天趋势看板、以及全链只读就绪度与降级语义已全部上线，后端 284 项 + 前端行为测试 + Vite 生产构建全通；真实 LLM 样本基准评测 `QA-S18-EVAL` 与容器端到端验收移交独立测试分支）。

- **S18-01 · 结构化证据研判报告与可核查引用**
  - 新增 `backend/apps/aiops/evidence.py`，升级 SRE Agent / 常规研判提示词协议与 `<AiEvidenceReportCard />` 标准组件，强制拆分为「**① 事实证据（带服务端核验的内部告警/故障/时间线/变更/拓扑/复盘可点击引用）**」「**② 根因推断与处置建议（只读声明）**」「**③ 缺失信息与未验证项**」三段式结构。
  - 服务端按 `workspace_id` 执行 O(1) 批量存在性核验：有效同空间引用返回真实标题与跳转路由；模型编造或跨空间 ID 标记 `verified=False`（零跨空间信息泄漏）、禁止前端跳转、自动追加 `citation_guard` 未验证项并点亮 `partial_degraded` 提示；失败或超时的只读 Agent 工具自动暴露为 `tool_degraded` 缺口；人工 `PATCH` 修订研判正文时自动重新核验引用。
- **S18-02 · 研判效果度量面板与无模型/配额降级体验**
  - 升级 `GET /api/v1/aiops/runs/eval-stats/` 与研判库看板：新增全局及分模型「证据引用核验率」、降级研判次数、以及近 14 天「研判次数 / 采纳与好评 / 平均耗时 / Token 消耗 / 有效与拦截引用」日维度趋势表。
  - 新增 `GET /api/v1/aiops/runs/readiness/` 与单次运行 `degradation_info` 统一只读降级契约（覆盖 `no_provider` / `quota_exhausted` / `cooldown_active` / `provider_timeout` / `provider_error` / `partial_degraded`，均标明 `core_chain_affected=False`），并在告警/故障研判面板与研判库顶部清晰呈现配置指引，确保无 AI 或配额耗尽时核心告警与值班响应链路零阻断。

### Sprint 18.1 · 极简顶栏、三态深浅主题与中英文双语体验 ✅ 已完成

> 状态：**纯前端体验升级已完成**（零后端模型/迁移/API 改动，不影响独立测试分支验证；前端行为测试与 Vite 生产构建全通）。

- **S18.1-01 · 极简顶栏裁剪与全站统一 `<AppearanceLocaleControls />` 组件**
  - 彻底移除遗留失效的 `TT`（字号切换）、`🔍`（被裁剪的旧菜单搜索）、`👕`（824 行旧版 `setings.vue` 主题抽屉）及 `繁體中文` 选项；主控制台顶栏收敛为 `[空间切换] · [文A] · [☀️/🌙] · [⛶ 全屏] · [用户菜单]`，全屏按钮修复重复监听器泄漏与异常捕获。
  - 沉淀统一标准控件 `<AppearanceLocaleControls />`，同步复用至 **主控制台顶栏**、**登录页右上角** 与 **对外公开状态页（紧邻订阅更新按钮）**，遵循 `AGENTS.md` 第 5 条全站统一交互规范。
- **S18.1-02 · 三态深浅主题（浅色 / 深色 / 跟随系统）与 Deep Navy Slate 暗黑模式**
  - 新增 `web/src/utils/appearance.ts`（持久化至 `bubusentry_appearance_mode`，默认 `system`），实时监听 macOS / 系统 `prefers-color-scheme: dark` 日出日落自动切换；在 `web/index.html` 注入首屏防白闪脚本；移除 `App.vue` 旧版破坏性 `Local.clear()` 缓存清空逻辑。
  - 引入 Element Plus 官方暗黑变量（`element-plus/theme-chalk/dark/css-vars.css`），重构 `web/src/theme/bubusentry-modern.scss` 与 `dark.scss` 去除 `:root` 与壳层 `!important` 浅色锁死，同步 `html.dark`、`data-theme="dark"` 与侧边栏 `header-logo-light.png` / `header-logo-dark.png` 自动切换，ECharts 图表与公开状态页横幅随深浅主题实时重绘。
- **S18.1-03 · 全站中英文双语（一期 + 二期 + 三期全站表格/按钮/子页深度覆盖）**
  - `i18n/index.ts` 启动即同步读取 `bubusentry_locale` 驱动 Element Plus、FastCrud 与路由标题；新增路由路径双语映射 `web/src/utils/menuI18n.ts`（仅翻译默认内置名与显式 `message.*` key，完整保留管理员自定义菜单改名）与统一响应式短语翻译层 `web/src/utils/uiI18n.ts`（独立 `vue-ui.d.ts` 模块扩充，零 TS 导出遮蔽）。
  - 覆盖登录页（关闭 `validate-on-rule-change` 防切语言误校验 + 绑定 `siteBg || loginBg`）、个人中心、对外状态页（稳定分组键、渲染时动态翻译错误/通告状态、保护自定义标题）、系统管理核心 `fast-crud` 页面（用户/角色/日志/通用列与 FastCrud 内置双语包）、全部高频公共组件与 33 个 BubuSentry 业务页面的 411 个表格列头与 218 个标准按钮。
- **S18.2 · 商业化文案精修与暗黑高对比度收口**
  - 建立成对明暗语义强调色令牌（`--ah-tint-*`），全仓替换 19 个文件中的浅色/渐变强调卡片（含故障强相关变更卡 `#fffbfa`），消除暗色低对比度隐患。
  - 重构标签管理弹窗（`TagManagementTab.vue`）及 SLA/路由/通知/CMDB/静默/抑制等页面文案，清除「纳管」「零硬编码纯净默认态」「热路径零 I/O」等研发黑话，输入框仅保留简短示例并将规则说明放入常驻帮助提示，同时收口 `zh-cn.ts` / `en.ts` 词典键 100% 对等且清理冗余死 key。

### Sprint 18.3 · 全站英文补齐与商业化表单文案规范化 ✅ 已完成

> 严格遵循 `AGENTS.md` 第 12 条「商业化文案规范与架构化国际化」：按业务域拆分 `web/src/i18n/pages/bubusentry/<domain>/{zh-cn,en}.ts`（由 `i18n/index.ts` 自动聚合），抽象共享枚举/状态/校验/反馈词条与公共组件，**严禁新增 `isEn ? ... : ...` 三元表达式或 `if/else` 语言分支**；同步治理全站新建/编辑表单（去除「商业 / XX / Demo / 纳管 / 沉淀」等非商业化表述、`placeholder` 精简不截断、说明移至常驻 `.field-help`、禁止预填硬编码中文业务值、杜绝中英混杂按钮）。

- **S18.3-01 · 高频核心响应流（6 页 + 2 公共大组件）**
  - 范围：`alerts/index.vue`、`incidents/index.vue`、`oncall/index.vue`、`routing/index.vue`、`notifications/index.vue`、`components/bubusentry/AiDiagnosisPanel.vue`、`components/bubusentry/MarkdownEditor.vue`。
  - 抽象共享告警/故障级别、状态流转、时间线动作、值班/升级与投递状态词条及公共表单提示模式；替换全部现有 `isEn` 三元与硬编码中文弹窗/抽屉/Toast。
  - 验收：该批文件零 `isEn ?` 三元与零硬编码中文残留，词典键树与插值 100% 对齐，全仓 `tsc --noEmit` ≤ 25 基线，Vite 生产构建与行为回归通过。
- **S18.3-02 · 治理规则、状态页、复盘与集成中心（16 页 + 剩余公共组件）**
  - 范围：`statuspage/index.vue`（重构状态页新建/编辑弹窗：去「商业状态页 / XX 支付 / XX Tech」、副标题默认留空不预填中文、路径与通道说明下沉至 `.field-help`、统一按钮语言）、`postmortems/index.vue`、`workspaces/index.vue`、`analytics/{index,SlaGovernancePanel}.vue`、`workflows/index.vue`、`enrichments/{index,DynamicRulesTab,StaticSourcesTab}.vue`、`silences/index.vue`、`inhibits/index.vue`、`changes/index.vue`、`topology/index.vue`、`runbooks/index.vue`、`integrations/{index,DryRunDebugger}.vue`、`heartbeats/index.vue`、`openplatform/index.vue`、`cmdb/{index,CmdbSyncTab}.vue`、`identity/index.vue`、`aiops/{runs,config,providers,AgentToolsTab}.vue`、`hub/index.vue` 及剩余 `components/bubusentry/*`。
  - 验收：全部 33 个 BubuSentry 业务页面与 11 个公共业务组件零 `isEn ?` 三元、零硬编码中文残留、无预填中文业务默认值，词典键树/插值对齐且零死键。
- **S18.3-03 · 系统管理剩余模块收口 & P2-6 顺带清理**
  - 范围：`dept`、`menu`、`config`（`formContent.vue` / `addContent.vue`）、`dictionary`（含 `subDict`）、`role`（权限与成员抽屉）、`user/index.vue`、`personal/index.vue`、`fileList`、`apiWhiteList`、`columns`；统一复用 `createLocalizedDict` / `createLocalizedStaticDict` 与系统管理共享词条。
  - 顺带收敛 `backend/apps/common/secrets.py` 嵌套中间组 `clear_value` 递归语义（P2-6）并补齐后端回归用例。
  - 验收：全站（BubuSentry 业务台 + 系统管理）切换英文零中文残留、零中英混杂，全量后端 pytest、前端行为/SSR/全仓 `tsc` 基线与 Vite 生产构建全通过。

### Sprint 18.4 · 响应台抽屉化分层架构与 4px 设计令牌升级 ✅ 已完成

> 目标：解决故障台、告警台与 AI 研判区“信息全铺同屏、三列窄条挤压”的认知过载问题——**不砍任何功能、不碰后端接口**，以**全宽列表 + 右侧大抽屉 + 渐进式披露**重构响应台信息层级，并同步沉淀 4px 间距体系、等距内缩圆角 Token 与窄屏详情抽屉兜底。

- **S18.4-01 · 4px 间距/等距内缩圆角 Token 体系与公共 `<FocusDetailDrawer />` 组件**
  - 在 `web/src/theme/bubusentry-modern.scss` 补齐 `--ah-space-*`（4px 倍数）、`--ah-radius-*` 与嵌套内缩圆角令牌（`外圆角 = 内圆角 + 内边距`）以及统一响应大抽屉响应式样式（桌面 ~72% 宽，平板 92%，`< 768px` 窄屏全宽 100%）。
  - 抽取全站复用组件 `web/src/components/bubusentry/FocusDetailDrawer.vue`，封装吸顶头部、进度索引、`↑/↓` 键盘切单、`Esc` 关闭与移动端窄屏兜底。
- **S18.4-02 · AI 研判渐进式披露重构（`AiDiagnosisPanel` / `AiEvidenceReportCard` / `aiops/runs`）**
  - 视图模式清晰分流为「结构化焦点 / 完整报告 / Markdown 原文」，存在结构化报告时不再同屏重复渲染两份正文。
  - 三段式证据卡片告别三列窄竖条挤压，改为焦点分页视图（默认聚焦「根因推断与处置建议」宽幅阅读区，顶部计数胶囊一键切换「事实证据」「缺失与未验证项」或「全览」）。
  - SRE Agent 多步工具调用轨迹（JSON）与 Prompt 上下文快照收敛为单行紧凑摘要条，点击滑出二级抽屉并默认按步折叠 JSON。
- **S18.4-03 · 故障响应台（`incidents/index.vue`）全宽列表 + 右侧大抽屉**
  - 取消常驻左右分栏，升级为全宽态势列表（保留范围条、快捷认领/解决、多选批处理、作战室/AI 徽标与瀑布流加载），点击任一行或 `?incident_id` 深链从右侧滑出 `<FocusDetailDrawer />`，支持 `↑/↓` 切换上下故障。
- **S18.4-04 · 实时告警台（`alerts/index.vue`）宽幅工作台 + 右侧大抽屉**
  - 保留左侧可折叠标签分面与宽幅实时告警流（支持按标签分组折叠与多选批量处置），移除右侧常驻窄详情栏，点击任一告警或 `?alert_id` 深链从右侧滑出 `<FocusDetailDrawer />`，窄屏下左侧分面支持收起。
- **验收**：中英文 100% 对齐无死键、4px 间距与等距内缩圆角令牌落地、新增抽屉与渐进披露前端回归用例、`tsc --noEmit <= 19` 基线与 Vite 生产构建全通。

### Sprint 18.5 · 彻底去 FastCrud 化与系统权限极简化（方案二）✅ 已完成

> 状态：**阶段 A～E 开发、四轮 Codex 独立复审（R1～R10 全部关闭）及全站系统管理 6 页一致性收口已全部完成**（基线 `0347702`）：SQLite 与真实 PostgreSQL 15.20 全量 `pytest` 均 100% 通过、4 个 `@fast-crud/*` 依赖与 9 张退役模型/接口彻底清零、`web/dist` 包体由 `10.88 MiB` 缩减至 `8.05 MiB`（`-26.0%`）；同时完成公共抽屉 `onDeactivated` 跨页清场、告警抽屉多选标签实时命中条、故障深链列表滚动定位与 `dept_info` 递归计数修复。MySQL 8 与真实浏览器/Redis/Celery 端到端验收（`QA-S18.5`）随测试分支全量重验。
>
> 定位：彻底拔除 `dvadmin` 遗留的「菜单按钮权限 / 字段列权限 / 接口白名单 / `@fast-crud/fast-crud`」过度设计体系，让「系统管理」与 BubuSentry 主业务台在**权限模型、组件底座、交互规范、视觉风格与代码复杂度**上完全统一。严格遵循 `AGENTS.md` 边界与 12 条设计规范。

- **S18.5-01 · 后端系统权限极简重构（收口为「平台级 + 协作空间四级 RBAC」两层模型）**
  - **明晰两层边界**：
    - **平台层**：以 `is_effective_superuser`（严格排除 Workspace API Key）作为系统级管理唯一权威边界，覆盖用户、部门、角色、组织与身份同步、系统配置与审计日志及新建协作空间；`is_staff` 与组织 `admin` 角色均不授予隐式平台权力；普通登录用户仅可读写个人资料、修改本人密码及读取按用途授权的最小目录信息。
    - **空间层**：完整保留既有协作空间四级 RBAC（`OWNER > ADMIN > MEMBER > VIEWER`）及保存于 `Workspace.settings['rbac_grants']` 的部门/角色批量映射（映射不得授予 `OWNER`）；`Role` 回归为纯粹的组织/岗位角色分组，不再挂接逐菜单、逐按钮、逐字段权限配置。
  - **移除过度设计的后端权限链路**：移除 `CustomPermission`、`CustomDataPermissionFilter` 中对 `MenuButton`、`RoleMenuButtonPermission`、`MenuField`、`ApiWhiteList` 的依赖与对应 ViewSet/Serializer/路由，替换为显式、可审计的 DRF 权限类（`IsPlatformSuperuser` / `IsAuthenticated` + 资源归属校验），严守既有 P0/P1 安全契约（禁止非超管篡改 `is_superuser`/`user_id`、敏感配置加密脱敏与留空保留、用户导入更新不覆盖原密码、响应排除密码哈希、审计日志递归脱敏）。
  - **简化初始化与导航**：`bootstrap_bubusentry` 不再需要维护百余条 `MenuButton` 种子数据；评估将侧边栏路由收口为声明式静态路由 + 角色可见性控制（彻底下线「菜单管理」）。
- **S18.5-02 · 前端彻底卸载 `@fast-crud/fast-crud` 与冗余权限 Store**
  - 卸载 `@fast-crud/fast-crud`、`@fast-crud/ui-element`、`@fast-crud/fast-extends` 及遗留 `web/src/plugin/permission/`、`web/src/stores/btnPermission.ts`，彻底消除 `BtnPermissionStore` 双份定义与 `show: auth(...)` 静态求值异步竞态。
  - 权限门控收敛为基于 `useUserInfo().userInfos.is_superuser` 与 `useWorkspaceStore().activeCapabilities` 的响应式辅助函数，杜绝“超管被前端空权限表锁死”类缺陷。
  - 全站彻底移除 FastCrud 默认 6 按钮黑色 `toolbar`，统一复用 Element Plus 原生表格、`<PaginationBar />`、`<TableSearchInput />`、`<FocusDetailDrawer />` 与 4px 间距 / 等距内缩圆角设计令牌。
- **S18.5-03 · 系统管理核心 6 页原生重写 & 遗留冗余页清理**
  - **用户管理（`system/user`）**：左侧部门树筛选 + 原生服务端分页表格，支持搜索、新建、双击快速编辑、启停、服务端受控重置密码（前端零接触密码）、基于插件元数据的 IM 身份查看/覆盖与 Excel 导入导出。
  - **部门管理（`system/dept`）**：部门树 CRUD/排序 + 紧凑部门概览条（负责人/人数/简介，彻底移除无关的员工性别饼图）+ 部门成员表格（支持双击编辑）。
  - **角色管理（`system/role`）**：角色 CRUD + 双击快速编辑 + 成员绑定抽屉（聚焦角色人员维护与协作空间批量授权联动，移除复杂的逐菜单按钮/列权限树）。
  - **系统配置（`system/config`）**：原生分组表单，完整保留敏感凭证密码框、脱敏占位、留空保留原密文、显式 `clear_value` 清空、全批原子保存与最外层事务提交后单次缓存刷新。
  - **登录日志 & 操作日志（`system/log/{loginLog,operationLog}`）**：只读服务端分页表格 + 条件筛选 + 详情抽屉（严格保留脱敏后审计展示）。
  - **下线冗余遗留页面**：清理 `system/menu`、`system/columns`、`system/whiteList` 及无业务入口的 `system/fileList`（`system/dictionary` 依评审结论决定收敛为枚举或保留极简只读/配置入口）。
- **S18.5-04 · 需重新验证的模块清单、自动化回归与发布门禁**
  - **后端自动化回归（`pytest`）**：
    - 平台权限与零信任：`is_effective_superuser`、普通用户 `403` 越权拦截、禁止篡改 `is_superuser`/`user_id`、Workspace API Key 隔离、协作空间 `OWNER/ADMIN/MEMBER/VIEWER` 及 `Workspace.settings['rbac_grants']`（按部门/角色批量映射）无回归；
    - 凭证与审计安全：系统配置加密落库/脱敏读取/留空保活/显式 `clear_value`（含嵌套组与非法重复键拒绝）、全批预校验回滚零脏缓存与最外层单次刷新、匿名初始化零凭证泄露、审计日志递归脱敏（含数字与字符串 ID）；
    - 用户/组织闭环：用户响应排除密码哈希、服务端受控重置密码、Excel 导入更新保留原密码与性别枚举往返、IM 权威身份绑定/改绑/解绑即时撤销、组织目录同步至 `Dept`/`Users` 一致性；
    - 全新空库迁移基线：空库执行全量 `migrate` + `bootstrap_bubusentry` 幂等验证（零遗留 `MenuButton` 依赖，超管开箱可用）。
  - **前端自动化回归（`tests/test_frontend_r4_behavior.mjs` & 构建检查）**：
    - 彻底卸载 `@fast-crud/fast-crud` / `@fast-crud/ui-element` / `@fast-crud/fast-extends` 与 `BtnPermissionStore` 断言，Vite 生产构建产物零 FastCrud chunk；
    - 全站 6 个原生系统管理页 + 个人中心 + 登录页纳入 `AGENTS.md` 第 12 条守卫（零硬编码中文、零 `isEn ?` 三元、全量 `vue-i18n` 编译器零报错、零死键、深浅双主题高对比度）；
    - 核心交互回归：双击编辑、服务端分页、敏感配置表单留空保活与显式清空校验、声明式静态路由按角色可见性切换、全仓 `tsc --noEmit` 诊断数由 19 降至 12（改动文件 0 诊断）。
- **已落地的四项核心架构决定**：
  1. 平台管理写权限统一收敛为 `is_effective_superuser`（严格排除 Workspace API Key），保留 `Dept` / `Role` 与空间四级 RBAC 批量映射；
  2. 前端收口为单一声明式静态路由，彻底下线 `Menu` / `MenuButton` / `MenuField` / `ApiWhiteList` 表与页面；
  3. 退出通用字典 CRUD，固定枚举统一契约与双语映射，动态选项由领域或插件元数据提供；
  4. 彻底卸载 `@fast-crud/*` 全家桶并重写系统管理 6 页（用户/部门/角色/配置/登录日志/操作日志）。

### Sprint 18.6 · 架构门禁、领域命令层收口与核心大文件治理 ✅ 已完成

> 目标：将对 `AGENTS.md` 铁律的遵循从“靠高强度人工复审兜底”升级为“**结构上很难写错、违规时 CI 自动红灯**”，同步清理三处存量架构债、收口跨入口写操作命令层并拆分核心巨石文件，为 V1.1 全面重测与长期演进打牢商业级工程底座。

- **S18.6-01 · 存量架构债清零与可执行 CI 架构门禁 ✅ 已完成**
  - **清理三处存量债**：
    1. `backend/core/utils/request_util.py` 移除硬编码外网 `https://ip.bubusentry.com/ip/analysis`，默认关闭外网 IP 解析（杜绝私有化内网登录超时卡顿 5s 与未声明数据出站），改为按 `BUBUSENTRY_IP_ANALYSIS_URL` 显式配置启用；
    2. 在 `backend/apps/workspace/org_resolver.py` 沉淀统一的启用角色查询原语（`get_user_active_roles` / `get_user_active_role_names` / `get_user_active_role_ids`，复用预取缓存），清理 `build_org_directory`、`workspace/views.py` 与各 Serializer 中的手写重复过滤；
    3. 合并 `backend/apps/workspace/grants.py` 中 `resolve_user_workspace_role` 与 `resolve_user_workspace_roles_map` 两套并行逻辑至唯一核心算法 `_resolve_user_workspace_roles_core`。
  - **建立权威「权限与不变量归属表」与 AST 静态门禁（`tests/test_architecture_guardrails.py`，纳入 `pytest` 必跑）**：
    - 允许列表之外直接读写 `.is_superuser`、手写 `is_active = False` 绕过末位超管保护、或硬编码 `role_code == "owner"` → 直接失败；
    - 业务代码对外 HTTP 调用（`requests.*` / `httpx.*`）缺少显式 `timeout=` → 直接失败；
    - 业务代码出现硬编码公网/本机域名（`ip.bubusentry.com`、`localhost`、`127.0.0.1` 等，排除测试与文档占位）→ 直接失败；
    - 为存量宽泛 `except ...: pass` 建立**只减不增的基线白名单**，阻止任何新增静默吞异常。
- **S18.6-02 · 核心写操作收口至统一 Domain Command Service 层 ✅ 已完成**
  - 建立 `backend/apps/alerts/commands.py` 与 `backend/apps/incidents/commands.py` 作为告警与故障高频写动作单一权威入口（涵盖 `handle_alerts`、`batch_close_alerts`、`set_alert_severity`、`add/remove/sync_alert_labels`、`ack/unack/resolve/reopen/snooze/reassign/merge_incidents`、`set_incident_labels`、`batch_execute_incident_action` 等），同步修复 `batch_close` 漏调 `reconcile_inhibited_alerts`；
  - HTTP ViewSet、工作流自动化引擎、IM ChatOps 入站回调、作战室与 MCP Server 全部只组合调用对应 Command，并由 AST Gate 9 自动守护，确保权限校验、状态流转、评论策略、标签索引同步、审计与通知触发仅实现一次。
- **S18.6-03 · 核心巨石文件模块化拆分与宽泛异常收窄 ✅ 已完成**
  - **后端拆分**：将 `backend/apps/pipeline/tasks.py` 由 **2,185 行**收敛为 **175 行**薄 Celery 任务外观层，按职责拆出 `ingest_service.py`（入库租赁与子项台账）、`dispatch_service.py`（首波与增量派发重试）、`escalation_service.py`（多级升级阶梯与 Beat 兜底恢复）、`maintenance_service.py`（自动恢复/静默抑制心跳同步/历史分批清理）四个独立领域服务，并由 Gate 10 守护外观层上限（`<= 250` 行）；
  - **前端拆分**：从 `alerts/index.vue`（-511 行）与 `incidents/index.vue`（-524 行）拆出 7 个独立 Vue 3 `<script setup lang="ts">` 子组件（`AlertDecisionTraceTab` / `AlertActionLogsTab` / `AlertFacetsSidebar` / `IncidentTopologyTab` / `IncidentChangesTab` / `IncidentSimilarTab` / `IncidentStatusPublishDialog`），全量接入 `vue-i18n` 与 `--ah-*` 设计令牌；
  - **异常语义收窄**：消除 10 个核心模块（`pipeline/{tasks,dedup,locks}`、`alerts/broadcaster`、`incidents/service`、`notifications/notifiers/providers`、`openplatform/{dispatcher,middleware}`、`application/url_utils`、`core/utils/request_util`）中 30 处静默 `except ...: pass`（并修复 `dedup.py` 缺失 `logger` 隐患），将全仓静默吞异常门禁基线由 **64 处（33 文件）收紧至 34 处（22 文件）**。
- **验收**：三处存量债清零且附回归测试、`test_architecture_guardrails.py` 10 项门禁 + 行为回归全部通过（含合成违规红灯自测）、全量后端回归 + 前端行为/类型/生产构建零回归。

### Sprint 18.7 · 全仓高 ROI 架构债收口（第一、二档，不动第三档）✅ 已完成

> 目标：按 ROI 分档治理存量技术债——优先清零会影响开发正确性与排障可观测性的质量债（TS 诊断归零、静默 `except: pass` 清零、死文件清理），再按高频改动优先级分批拆分超千行核心引擎与前端大页。
> **明确不动（第三档，风险大于收益）**：`backend/apps/incidents/models.py`（1,059 行声明式模型）、`backend/apps/notifications/plugins/{wecom_aibot,feishu_ws}.py`（独立长连接插件，留待 Sprint 19 改富卡片时顺手拆）以及 21 个 800–1,000 行健康区间文件（Gate 11 已锁死只减不增，触及再拆）。
> 执行铁律：严格遵循 `AGENTS.md` 第 14 条及 `.agents/skills/{bubusentry-frontend-modular,bubusentry-backend-architecture}/SKILL.md`，**一次只做一小批、每批独立验证并立即收紧门禁基线**。

- **S18.7-01 · 第一档质量债归零（TS 12→0、静默 `except: pass` 34→0、清理死文件）✅ 已完成**
  - 删除全仓零引用的遗留主题抽屉 `web/src/layout/navBars/breadcrumb/setings.vue`（824 行）。
  - 清零全仓存量 12 条 `tsc --noEmit` 诊断（`web/src/utils/{arrayOperation,request,websocket}.ts`、`web/src/views/interface/index.ts`），并将 `.github/workflows/ci.yml` 与 `tests/test_frontend_r4_behavior.mjs` 的 TS 诊断上限由 `12` 收紧至 **`0`**。
  - 清零 `SILENT_EXCEPT_PASS_BASELINE` 剩余 34 处（22 文件）静默 `except ...: pass`，全部转为带日志记录的显式处理或 `contextlib.suppress`（纯控制流场景），将 Gate 7 基线收紧至 **`{}`（0 容忍）**。
- **S18.7-02 · 第一档核心模块拆分（两大后端执行引擎 + 最大前端大页）✅ 已完成**
  - `backend/apps/workflows/engine.py`（1,539 → **595** 行，拆出 `graph.py` 308 行与 `actions.py` 654 行；保留原导入兼容，并将 `actions.py` 纳入 Gate 9 写命令边界守护）。
  - `backend/apps/aiops/engine.py`（1,460 → **662** 行，拆出 `context_builder.py` 616 行与 `quota.py` 304 行；保留原导入与测试 patch 兼容）。
  - `web/src/views/bubusentry/postmortems/index.vue`（1,949 → **755** 行，拆出 `PostmortemEditorDrawer.vue` 516 行、`PostmortemActionDialogs.vue` 557 行、`PostmortemUtilityDialogs.vue` 348 行与 `postmortemUtils.ts` 44 行）。
  - 以上三项已全部移出 `LEGACY_PY_LINE_BASELINE` / `LEGACY_VUE_LINE_BASELINE`，并纳入 Gate 10 模块化边界门禁。
- **S18.7-03 · 第二档前端超千行拆分（第 1 批：接入源 / AI 研判面板 / 拓扑 / 排班 Tab）✅ 已完成**
  - 同步升级 Gate 11 行数治理模型：800 行软触发线 + 1,000 行默认门禁 + 显式评审豁免表 `AUDITED_FILE_LINE_EXEMPTIONS`（承载第三档 3 个声明式/长连接插件文件，锁死只减不增）。
  - `web/src/views/bubusentry/integrations/index.vue`（1,364 → **299** 行，拆出 `IntegrationSecretBanner`、`IntegrationAdapterCatalog`、`IntegrationInstancesTable`、`IntegrationFormDialog`、`IntegrationRotateDialog`）。
  - `web/src/components/bubusentry/AiDiagnosisPanel.vue`（1,326 → **828** 行，拆出 `AiMatchedRunbooksCard`、`AiRunsHistoryStrip`、`AiRunSuggestedTitleBar`、`AiRunInlineEditor`、`AiToolTraceList`、`AiRunFeedbackBar`）。
  - `web/src/views/bubusentry/topology/index.vue`（1,282 → **527** 行，拆出 `TopologyGraphSidebar`、`TopologySvgCanvas`、`TopologyFormDialogs`）。
  - `web/src/views/bubusentry/oncall/OnCallSchedulesTab.vue`（1,266 → **549** 行，拆出 `OnCallCalendarCard`、`OnCallScheduleDialogs`）。
  - 以上四项已全部移出 `LEGACY_VUE_LINE_BASELINE` 并纳入 Gate 10 模块化边界门禁。
- **S18.7-04 · 第二档前端超千行拆分（第 2 批：路由 / 身份源 / AI 研判库 / 工作流编辑器 / 标签管理）✅ 已完成**
  - `web/src/views/bubusentry/routing/index.vue`（1,232 → **397** 行，拆出 `RoutingRuleDialog`、`RoutingReplayDrawer`）。
  - `web/src/views/bubusentry/identity/index.vue`（1,186 → **509** 行，拆出 `IdentityProviderDialog`、`IdentitySyncDialogs`、`IdentityLoginPolicyTab`）。
  - `web/src/views/bubusentry/aiops/runs.vue`（1,141 → **763** 行，拆出 `AiRunsEvalSummary`、`AiRunsTable` 并复用 `AiToolTraceList`）。
  - `web/src/views/bubusentry/workflows/WorkflowEditorDrawer.vue`（1,100 → **750** 行，拆出 `WorkflowStepPalette`、`WorkflowStepInspector`）。
  - `web/src/views/bubusentry/enrichments/TagManagementTab.vue`（1,058 → **624** 行，拆出 `TagRenameDialog`、`TagBindAlertsDrawer`）。
  - **里程碑达成**：`LEGACY_VUE_LINE_BASELINE = {}` 彻底清空（全仓所有 `.vue` 文件均 ≤ 1,000 行）并纳入 Gate 10 模块化边界守卫。
- **S18.7-05 · 第二档后端核心业务拆分（故障服务 / 状态页视图 / 统计 Celery 瘦壳）✅ 已完成**
  - `backend/apps/incidents/service.py`（1,448 → **502** 行，拆出 `routing_decision.py` 580 行与 `outbound.py` 431 行；完整保留全部导出与测试 patch 兼容）。
  - `backend/apps/statuspage/views.py`（1,314 → **475** 行，拆出 `serializers.py` 620 行与 `public_views.py` 268 行；`public_urls.py` 直连 `public_views`，`views.py` 保留向后兼容导出与 patch 路由）。
  - `backend/apps/analytics/tasks.py`（467 → **37** 行纯 Celery 入口薄壳，抽离 `aggregation_service.py` 481 行；保留原任务名、导入与测试 patch 兼容）。
  - **收官里程碑**：`LEGACY_PY_LINE_BASELINE = {}`、`LEGACY_VUE_LINE_BASELINE = {}` 与非插件运行期 `SILENT_EXCEPT_PASS_BASELINE = {}`（Gate 7 覆盖非 `plugins/` 运行期代码，插件层单独治理）全部清零，全仓 `tsc --noEmit` 保持 0 诊断。
- **第三档「不主动硬拆、触及再拆」观察清单（基线 `e573b26` + R2–R5 修复复扫：800 行人工触发线 / 1,000 行 CI 门禁）**
  - 后端 **3 个**显式评审豁免文件（由 Gate 11 `AUDITED_FILE_LINE_EXEMPTIONS` 逐一锁死只减不增）：`incidents/models.py`（1,059）、`notifications/plugins/wecom_aibot.py`（1,080）、`notifications/plugins/feishu_ws.py`（1,034）。
  - 前端 **10 个** 800–1,000 行观察文件（800 行软触发、1,000 行 CI 硬门禁）：`alerts/index.vue`（969）、`incidents/index.vue`（921）、`oncall/ServiceCalendarTab.vue`（884）、`openplatform/OpenplatformApiKeysTab.vue`（870）、`statuspage/public.vue`（866）、`enrichments/CmdbSyncTab.vue`（840）、`components/bubusentry/AiDiagnosisPanel.vue`（828）、`notifications/NotificationChannelsTab.vue`（826）、`workflows/index.vue`（820，S18.8-03 拆出两张 Tab 后缩减 159 行，保留壳层竞态锁与共享池）、`aiops/AiStrategyConfigTab.vue`（810，S18.8-03 拆出的单 Tab 策略表单组件）。
  - 后端 **12 个** 800–1,000 行观察文件（800 行软触发、1,000 行 CI 硬门禁）：`incidents/insights.py`（1,000，扩展前宜先评估）、`incidents/commands.py`（994，S18.8-02 迁入时间线编辑后贴近千行上限，后续新增写命令前先拆分）、`notifications/plugins/dingtalk_stream.py`（989）、`incidents/warroom.py`（989）、`statuspage/services.py`（937）、`incidents/views.py`（872）、`notifications/models.py`（869）、`notifications/plugins/stateless.py`（864）、`incidents/serializers.py`（854）、`alerts/commands.py`（837，S18.8-01/02 统一批量标签与操作日志编辑后进入观察区间）、`openplatform/dispatcher.py`（831）、`notifications/plugins/sms_voice.py`（817）。
  - 汇总口径：800–1,000 行观察文件共 **22 个**（前端 10 + 后端 12），另加 **3 个显式豁免**。

### Sprint 18.8 · 高耦合前后端入口架构治理（20 项专项计划）✅ 已完成

> 目标：在不影响当前 V1.1 封版复验的前提下，按「先收口后端高风险写边界、再拆解前端多区域页面」的顺序，分批治理经复审盘点出的 **20 个高耦合入口文件**（后端 9 项 + 前端 11 项）。严格遵循 `AGENTS.md` 第 1–14 条与 `.agents/skills/{bubusentry-backend-architecture,bubusentry-frontend-modular}/SKILL.md`：保留全部业务策略、权限边界、审计与事务/异步副作用一致；每批独立验证（含空间切换、乱序、失败、重试、双语与交互回归）；若某项经实查不宜硬拆须记录理由与证据，不以单纯降行数结项。其余 **18 个仅观察文件** 与 **3 个显式豁免文件** 不计入本轮范围。

- **S18.8-01 · 高优先后端域边界收口（4 项：告警标签写入 / 状态页投递与修订 / 空间授权）✅ 已完成**
  1. `backend/apps/enrichments/views.py`（760 → **239** 行）：在 `apps/alerts/commands.py` 新增有类型批量标签命令（`apply_alert_labels_batch` / `rename_alert_labels_batch` / `remove_alert_label_batch`，内置键/值长度清洗、主键序行锁、索引同步、批量审计与 `on_commit` SSE），抽离 `apps/enrichments/services.py`（465 行），5 处标签写入全部收口并纳入 **Gate 9** 永久守卫。
  2. `backend/apps/statuspage/views.py`（475 → **313** 行）：将 `add-update`、`resolve-delivery` 人工核对/乐观锁/租约校验/单条重试调度与删除重算抽离至 `apps/statuspage/commands.py`（426 行，直连 `services.py` 无反向依赖 `views`），消除事务内提前 `return Response`；`statuspage/services.py` 维持 937 行不膨胀。
  3. `backend/apps/statuspage/serializers.py`（620 → **483** 行）：将 `StatusNoticeSerializer.create/update` 中的公告修订锁、草稿转发布门控与撤回作废投递统一收口至 `apps/statuspage/commands.py`，Serializer 回归校验与序列化职责。
  4. `backend/apps/workspace/views.py`（701 → **500** 行）：将只读组织成员展开收口至 `org_resolver.py`（382 行，同时将 `workspace/views.py` 移出 Gate 1 白名单），将超管组织成员增删、带行锁防覆盖的 `alert_policy` / `rbac_grants` 写入与成员批量导入收口至 `apps/workspace/commands.py`（244 行）。
- **S18.8-02 · 其余后端入口瘦身与查询分层（5 项）✅ 已完成**
  5. `backend/apps/alerts/views.py`（741 → **662** 行）：将处置评论修改联动 `closed_reason` 收口至 `apps/alerts/commands.py::edit_alert_action_log`（837 行，带行锁防历史覆盖），将已有告警静默回刷收口至 `apps/alerts/silence.py::apply_silence_rule_to_existing_alerts`（247 行，事务行锁 + 批量日志 + `on_commit` SSE）。
  6. `backend/apps/incidents/views.py`（901 → **872** 行）：将故障时间线编辑与修订历史审计收口至 `apps/incidents/commands.py::edit_incident_timeline`（994 行，带行锁）。
  7. `backend/apps/incidents/sprint6_views.py`（363 → **319** 行）：将复盘发布、关联故障时间线写入、批量行动项全量前置校验原子创建与 `transaction.on_commit` 指派催办收口至 `apps/incidents/postmortem_service.py`（643 行）。
  8. `backend/apps/identity/auth_views.py`（526 → **436** 行）：将 SSO 用户匹配、JIT 建档、属性回填、`ExternalUserMapping` 落库与 `sync_user_im_profile` 绑定抽离至独立 `apps/identity/sso_service.py`（134 行，复用 `sync_engine.pick_unique_username` 公开辅助函数）。
  9. `backend/apps/aiops/views.py`（734 → **497** 行）：将 244 行研判评估统计与 14 天趋势聚合抽离至纯只读查询层 `apps/aiops/eval_selectors.py`（250 行），独立验证聚合口径一致。
- **S18.8-03 · 前端系统管理与高频超 800 观察页拆分（第 1 批，5 项）✅ 已完成**
  10. `web/src/views/system/user/index.vue`（986 → **772** 行）：抽离 `UserResetPasswordDialog.vue`（125 行）、`UserImportDialog.vue`（159 行）与 `UserImBindingsDialog.vue`（139 行），全部补齐同步关闭会话失效与拉取代次保护，保留 `UserFormDialog.vue`、`getUserBoundIdentities` 与表格双击编辑。
  11. `web/src/views/system/role/index.vue`（589 → **287** 行）：抽离 `RoleFormDialog.vue`（164 行，带校验后/关闭会话锁）与高内聚 `RoleMembersDrawer.vue`（324 行，内聚「添加成员」子弹窗及角色切换/候选人代次隔离），保留 `onDeactivated` 关闭抽屉。
  12. `web/src/views/bubusentry/workflows/index.vue`（979 → **820** 行）：拆出 `WorkflowRulesTab.vue`（159 行）与 `WorkflowExecutionsTab.vue`（140 行），完整保留 `workspacePoolGen` / `execDetailGen` / `chanSearchGen` 竞态锁、共享资源池及既有 3 个抽屉/弹窗调度，并补齐空空间解除 `loading`/`execLoading`。
  13. `web/src/views/bubusentry/aiops/config.vue`（962 → **168** 行）：拆出 `AiStrategyConfigTab.vue`（810 行）与 `AiCorrelationConfigTab.vue`（188 行），通过实时 `getWorkspaceId` + `getWorkspaceScopeGen` 消除 Vue prop 刷新时序差，统一补齐切空间清空、迟到响应隔离与保存会话保护。
  14. `web/src/views/bubusentry/analytics/index.vue`（910 → **635** 行）：抽离高内聚 `AnalyticsCleanupDialog.vue`（449 行，内聚手动清理与定时保留策略两个子 Tab），补齐切空间自动关闭弹窗、清空预览/表单、概览拉取代次隔离与同空间重开会话保护。
- **S18.8-04 · 前端多区域管理页拆分（第 2 批，4 项）✅ 已完成**
  15. `web/src/views/bubusentry/enrichments/index.vue`（865 → **205** 行）：拆出 `EnrichmentTagRulesTab.vue`（409 行）与 `EnrichmentSourcesTab.vue`（717 行，高内聚包含数据源弹窗、静态条目抽屉及条目弹窗），通过实时 `getWorkspaceId` + `getWorkspaceScopeGen` 隔离切空间与迟到响应，保留跨源标签冲突提示联动及 `TagManagementTab` / `CmdbSyncTab`。
  16. `web/src/views/bubusentry/postmortems/index.vue`（755 → **512** 行）：拆出 `PostmortemReportsTab.vue`（195 行）与 `PostmortemActionsTab.vue`（318 行），壳层补齐 `workspaceScopeGen` 隔离元数据/复盘/行动项并发回包、`handleGenerated` 异步拉取后切空间防串开抽屉、空空间清空与 `onDeactivated` 抽屉/弹窗关闭。
  17. `web/src/views/bubusentry/identity/index.vue`（509 → **290** 行）：拆出 `IdentityProvidersTab.vue`（235 行）与 `IdentitySyncRunsTab.vue`（109 行），补齐分页/搜索拉取代次隔离与开关失败回滚（保留 `IdentityLoginPolicyTab` / `IdentityProviderDialog` / `IdentitySyncDialogs`）。
  18. `web/src/views/bubusentry/inhibits/index.vue`（545 → **123** 行）：拆出 `InhibitRulesTab.vue`（401 行）与 `DropRulesTab.vue`（353 行），统一补齐切空间代次隔离、空空间清空与同空间表单会话锁。
- **S18.8-05 · 前端低优先级页面收尾（第 3 批，2 项）✅ 已完成**
  19. `web/src/views/bubusentry/changes/index.vue`（676 → **451** 行）：抽离 `ChangeFormDialog.vue`（292 行）与 `ChangeWebhookSnippetDialog.vue`（105 行），统一补齐实时 `getWorkspaceId` + `getWorkspaceScopeGen` 切空间隔离、空空间清空、`onDeactivated` 关弹窗与同空间表单会话锁。
  20. `web/src/views/bubusentry/heartbeats/index.vue`（610 → **406** 行）：抽离 `HeartbeatFormDialog.vue`（248 行）与 `HeartbeatSnippetDialog.vue`（223 行），统一补齐切空间代次隔离、创建后刷新期间切空间防串开明文 Token 弹窗、同空间创建会话防抢占及 Token 显隐/轮换按监控实例会话隔离。

---

## 九、V1.2 演进规划：富交互 IM 协同与核心体验纵深打磨

> 以下迭代独立于 V1.1 封版验收范围（Sprint 1–18），聚焦核心链路纵深打磨而非横向堆砌外围模块，严格遵循 `AGENTS.md` 边界与规范 1–14（配置权归用户、零硬编码业务规则、预览与执行同源、复用领域服务、先拆后堆）。

### Sprint 19 · 全平台富交互 IM 故障卡片与作战室双向联动（7 批分步推进）✅ 已完成

- **S19-01 · 前置拆解 + 富卡片领域契约与回执索引底座（零厂商代码）✅ 已完成**
  - 先拆后堆（守 Gate 11）：拆出 `apps/incidents/warroom_chatops.py`（`warroom.py` 989 → 699 行）与 `apps/incidents/merge_commands.py`（`commands.py` 998 → 692 行），保留全部原有导出并纳入 Gate 9/10 永久守卫。
  - 沉淀平台无关 `IncidentCardSpec`（`apps/notifications/card_spec.py`）与可配置 `im_card_policy` 解析，无 CMDB/变更/AI 依赖时平滑省略不占位；新增双库兼容回执索引表 `IncidentMessageReceipt`（唯一约束 `(channel, external_message_id)` + 单调 `card_version`）。
  - 在 `BaseChannelPlugin` 扩展 4 项显式能力与默认 Fail-Closed/显式跳过契约：`card_update`、`warroom_sync_members`、`warroom_rename_group`、`warroom_archive_group`。
- **S19-02 · 统一卡片动作扩展 + 跨入口异步原地刷卡引擎 + 作战室动态联动与显式收录 ✅ 已完成**
  - 严格坚持 **Card-First**：保留存量斜杠指令不扩张，在 `inbound.py` 统一扩展 5 类卡片动作（`snooze` / `severity` / `reassign` 跨空间校验 / `create_warroom` 幂等 / `ai_triage` 只读）及 `evidence_capture` 意图。
  - 新增 `apps/notifications/card_sync.py`：跨入口 `on_commit` 异步原地刷卡引擎（锁外插件 I/O、单调 `card_version` 防乱序覆盖、`content_hash` 无变更跳过、单渠道失败隔离与脱敏、`EXPIRED` 止损）。
  - 新增 `apps/incidents/warroom_linkage.py`：空间可配 `warroom_policy`（默认保守态），支持转派/升级增量补拉成员（只增不踢）、结案防重复前缀改名、可选延迟归档与重开自动取消归档（Beat 锁内二次复验防竞态误归档）。
  - 在 `warroom_chatops.py` 新增显式证据收录 `ingest_warroom_evidence`（支持写入时间线或已有复盘改进项，按 `(incident_id, source_message_id)` 幂等防重，绝不静默抓全量聊天）。
- **S19-03 · 飞书 WebSocket 插件全能力标杆打通（`feishu_ws` 先拆后堆 + `feishu_card` / `feishu_chat` / `feishu_codec`）✅ 已完成**
  - 先拆后堆：拆出 `apps/notifications/plugins/feishu_card.py`、`feishu_chat.py` 与 `feishu_codec.py`，`feishu_ws.py` 由 1,034 行降至 **755 行**（全模块 ≤ 800 行，纳入 Gate 10 永久守卫并正式移出 Gate 11 超千行豁免名单）；在 `dispatcher.py` 建立平台无关的 `card_update` 自动回执落库钩子。
  - 全能力打通：消费 `IncidentCardSpec` 渲染富交互卡片（按钮 + 暂缓/改级/转派 `select_static` 下拉，转派候选人仅限当前空间 `MEMBER+`）；实装 `card_update`（`PATCH /im/v1/messages/:id` + 撤回/超窗 `expired` 止损）、`warroom_sync_members`（按 `open_id/user_id` 自动分组并按 50 人分批 + 扣减 `invalid_id_list`）、`warroom_rename_group`、`warroom_archive_group`；支持 `im.message.reaction.created_v1`（可配 `capture_emoji_types`，默认 `PIN`，置空可显式停用）与显式引用回复收录时间线/改进项；补齐中英文插件元数据。
- **S19-04 · 企业微信双插件打通（`wecom_app` + `wecom_aibot` 先拆后堆 + 超窗显式跳过语义）✅ 已完成**
  - 先拆后堆：抽离共享 `wecom_card.py`、`wecom_chat.py` 与 `wecom_aibot_inbound.py`，并把 `list_workspace_reassign_candidates` 沉淀至平台公共 `card_spec.py`；`wecom_aibot.py` 由 1,080 行降至 **778 行**（全模块 ≤ 800 行，移出 Gate 11 超千行豁免名单并纳入 Gate 10 永久守卫，全仓仅剩声明式 `incidents/models.py` 1 项豁免）。
  - 平台通用扩展：`NotificationResult.receipt_meta`、`BaseChannelPlugin.extract_receipt_meta` 与 `CardUpdateResult.meta_updates` 实现零厂商分支的回执元信息透传与原子写回（`response_code` 不落入 `VIEWER` 可见的 `delivery_evidence_json`）。
  - 双插件诚实打通：`wecom_app` 实装 `card_update`（72h 单次 `response_code` 完整卡片刷新，超窗 `expired` 止损、已消费/`appchat` 群消息显式 `skipped`）、`warroom_sync_members` & `warroom_rename_group`（`appchat/update`，不声明不存在的 `warroom_archive_group`）及 `SelectedItems` 下拉回调；`wecom_aibot` 实装富交互卡片、5 秒回调窗 `aibot_respond_update_msg` 完整刷新与群聊显式收录时间线/改进项（不伪造跨入口 `card_update`）。
- **S19-05 · 钉钉 Stream 插件全能力打通（`dingtalk_stream` 先拆后堆 + 可选场景群模板 ID 配置化建群/拉人）✅ 已完成**
  - 先拆后堆：拆出 `dingtalk_card.py` 与 `dingtalk_chat.py`，`dingtalk_stream.py` 由 989 行压至 **710 行**（全模块 ≤ 800 行，纳入 Gate 10 永久守卫）。
  - 全能力打通：消费 `IncidentCardSpec` 构建互动卡片 `cardParamMap`（严格 `String` 映射、向后兼容全部存量变量、转派候选人仅限当前空间 `MEMBER+`）与 ActionCard 兜底（重试内容 100% 保真）；实装 `card_update`（`PUT /v1.0/card/instances`，ActionCard 无 `out_track_id` 显式 `skipped`，404 标 `expired` 止损）、场景群 4 项生命周期（`create` 依赖用户可选 `scene_group_template_id`、`member/add` 只增不踢、`update` 改名 ≤ 30 字符、`disband` 归档解散）；升级 Stream 回调支持全动作刷新与群聊显式收录，补齐中英文插件元数据。
- **S19-06 · 新增原生 Slack 双向交互与作战室插件（`slack_app` + `slack_blocks` + `slack_api`，Socket Mode/HTTP 双模 + 双语元数据）✅ 已完成**
  - 首日模块化（守 Gate 10 / 铁律 11 零侵入）：新增 `slack_blocks.py`、`slack_api.py`、`slack_app.py`（全部 ≤ 600 行，纳入 Gate 10 永久守卫），零新增第三方 SDK 依赖、零数据库迁移、零修改业务分发与作战室引擎。
  - 全能力打通：消费 `IncidentCardSpec` 渲染 Block Kit（动作按钮 + `static_select` 暂缓/改级/转派下拉，严格限定当前空间 `MEMBER+`）并保重试内容保真；实装 `chat.update` 原地刷卡（消息/频道删档 `expired` 止损）、`conversations.create/invite/rename/archive` 作战频道全生命周期（支持公开/私有配置与频道名合规清洗）、Socket Mode (`apps.connections.open`) 与 HTTP 回调（`X-Slack-Signature` + ±5min 防重放 + `url_verification`）双模共存，以及 `reaction_added`（默认 `pushpin`，置空可停用）与显式指令收录；补齐中英文插件元数据并自动纳入全插件契约测试。
- **S19-07 · 前端配置化收口、作战室同步状态可见性与全矩阵验收 ✅ 已完成**
  - 后端策略与回执可见性（零数据库迁移）：在 `apps/workspace/commands.py` 与 `WorkspaceViewSet` 新增 `GET/PATCH /api/v1/workspaces/{id}/im-collab-policy/`（复用 `resolve_card_policy` / `resolve_warroom_policy` 统一严格校验，`VIEWER+` 只读、`ADMIN+` 原子写）；在 `card_sync.py` 沉淀白名单投影 `serialize_incident_card_receipts`（严禁泄露 `meta` / 企微 `response_code`），扩展 `GET /api/v1/incidents/{id}/warroom/` 返回 `scheduled_archive_at` 与 `card_receipts`，并新增 `POST /api/v1/incidents/{id}/warroom/sync-cards/`（`MEMBER+` 手动刷卡入口）。
  - 前端模块化落地与全双语守卫：新增独立子组件 `WorkspaceImCollabPolicyCard.vue`（挂于「协作空间 → 策略」Tab，支持增量 PATCH、零改动跳过、加载双拦截与空间切换代次锁）及 `IncidentCardReceiptsPanel.vue`（挂于故障抽屉作战室 Tab，展示各渠道卡片同步状态/跳过与失败原因及一键刷新按钮），补齐中英文词条与 Gate 10 / 行为守卫，全量后端回归、TS 零诊断与 Vite 构建全通。

### Sprint 20 · 配置可信度与响应台极速闭环（路线 A · 4 批，✅ 全部完成）

> 目标：不横向扩张外围模块，把现有「配置验证 → 响应处置 → 噪音治理」核心闭环打磨到可预判、不漏报、3 秒直达的商业化体验；优先复用既有领域引擎与标准组件，严格控制迁移数量。

- **S20-01 · 全链路告警仿真器（Pipeline Simulator）+ `QA19-06` 渠道级时间窗快照收口 ✅ 已完成**
  - 收口 `QA19-06` 尾项：在首次分发确定目标渠道时，按合并后的渠道级 `change_window_minutes` 选取并冻结关联变更（含显式空值），保证首发、重试与主动刷新三者在渠道覆盖场景下 100% 一致。
  - 新增无副作用全链路仿真服务与前端抽屉（复用 `adapters` / `enrichments` / `DropRule` / `SilenceRule` / `InhibitRule` / `routing_decision` / `oncall/engine` / `preferences` / `card_spec` 真实判定逻辑，绝不另写第二套规则）：支持输入原始告警 JSON 或一键选取历史告警，逐跳返回标准化结果、富化前后 Diff、降噪命中/跳过原因、路由与拓扑归并决策、值班解析、通知人偏好过滤及最终渲染卡片结构预览，并配备「仿真结果 === 真实执行结果」双轨一致性契约测试（零数据库迁移）。
- **S20-02 · 配置健康体检（Configuration Health Check）✅ 已完成**
  - 新增只读空间配置体检引擎（`GET /api/v1/pipeline/config-health/`，`VIEWER+` 只读可见、零数据库迁移、O(1) 批量查询零 N+1、零凭证与外部 ID 泄露）与公共排班空窗扫描器 `find_schedule_coverage_gaps`（复用至 S21-01）：覆盖路由死链、升级策略完整性、排班未来 7 天覆盖空窗与停用人员、插件驱动 IM 外部身份绑定缺失、插件驱动长连接网关离线（自动识别 Slack HTTP-only 模式免误报）及已启用接入源近 24 小时真实解析失败（绝不误报安静 0 事件源）共 6 项确定性检查。
  - 前端新增首页折叠提示卡 `HomeConfigHealthCard.vue`（零问题时仅在顶栏显示绿色健康徽标，零首屏高度占用）与复用域横幅 `<ConfigHealthBanner />`（挂载于路由、值班、通知、接入 4 个配置页，零问题自动隐藏，KeepAlive 切回自动复检，仅 `ADMIN+` 显示一键跳转配置入口）；严守 `AGENTS.md` 规范 3/4，仅诊断并解释原因，绝不擅自自动改派、补建策略或修改用户配置。
- **S20-03 · 响应台极速处置（批量暂缓/转派 + 键盘快捷键 + 已保存筛选视图）✅ 已完成**
  - 故障台 [IncidentScopeBar.vue](../web/src/views/bubusentry/incidents/IncidentScopeBar.vue) 与 [IncidentActionDialogs.vue](../web/src/views/bubusentry/incidents/IncidentActionDialogs.vue) 补齐风暴期高频「批量暂缓（Snooze）」与「批量转派（Reassign）」，后端统一复用 `apps/incidents/commands.py` 领域服务（严格复核 `MEMBER+` 归属与跨空间边界、并发行锁跳过已解决单并明确返回 `processed_ids / skipped_ids / skipped_reasons`），完整保留审计时间线、作战室成员联动与跨入口原地刷卡。
  - 告警台与故障台复用 `useWorkbenchShortcuts.ts` 与 `<ShortcutHelpDialog />` 补齐高频键盘快捷键（`/` 聚焦搜索、`a` 认领/处理中、`r` 解决/关闭、`s` 暂缓、`?` 快捷键速查浮层；输入框/编辑器/弹窗/IME/修饰键聚焦及 `<keep-alive>` 切出时自动静默防误触，处置类按键严格要求已打开抽屉或已选中条目）。
  - 新增告警台/故障台**已保存筛选视图（Saved Views）**（单张极简兼容表 `saved_filter_views`，通过非空 `scope_owner_key` 保证 PG15 + MySQL8 + SQLite 唯一约束完全一致）：支持个人私有视图（`VIEWER+` 仅本人可见可改）与空间共享视图（`ADMIN+` 维护、`VIEWER+` 只读复用）全量 CRUD、双击快速编辑、置顶排序、白名单筛选校验与严格 `workspace_id` 多租户隔离。
- **S20-04 · 从噪音直达治理闭环 + 静默页模块化收尾 ✅ 已完成**
  - 新增跨页一次性规则预填引擎 `web/src/utils/ruleDraftPrefill.ts`（严格绑定 `workspaceId`、5 分钟过期与一次消费、切空间立即清空作废），在实时告警抽屉（`AlertDetailBody.vue`）与「治理分析 → Top 噪音源」（独立拆分 `AnalyticsTopNoiseCard.vue`）提供一键带当前标签/标题/主机/接入源（按唯一 `integration_id` 防同名扩大范围，并对 `severity` 等规范字段对齐顶层值）预填规则名称与匹配条件拉起「新建静默 / 抑制 / 丢弃 / 路由规则」弹窗（草稿仅预填、顶部展示来源提示条，仍由用户确认保存，零静默落库），同步拉齐后端 `integration_id` / `integration_name` / `adapter_type` 规范匹配字段在 `run_mapping_pipeline`、仿真器、实发路由、`/routing-rules/preview/`、历史回放与决策链路 6 处一致性。
  - 模块化拆解 `web/src/views/bubusentry/silences/index.vue` 为瘦壳列表页 + 独立弹窗与维护窗口预览组件 `SilenceRuleDialog.vue`，补齐空间切换竞态锁、失活关窗与双语词条（零数据库迁移）。

### Sprint 21 · On-Call 值班防漏与平台自观测打磨（路线 B · 3 批 + 1 选配，待实施）

> 目标：补齐值班团队最关心的防漏班/交接体验与私有化运维自观测可见性，同步收尾超 800 行软线存量模块。

- **S21-01 · On-Call 排班空窗预警 + 日历点选一键替班 + 个人 `.ics` 日历订阅**
  - `OnCallCalendarCard.vue` 自动计算并高亮标红未来 14 天无人值班空窗段（Coverage Gaps），支持在日历日期格直接点击发起该时段临时替班（Quick Override）。
  - 在「个人中心 / 我的值班」新增个人排班只读 `.ics`（iCalendar）订阅链接（单张极简 Token 表或安全字段，Token 仅哈希/密文落库、创建时展示一次、支持随时轮换与吊销、严格仅返回本人所属空间班次，严禁越权泄露他人排班）。
- **S21-02 · 可选值班交班摘要（On-Call Handoff Digest）**
  - 新增交班摘要汇总服务：统计交班节点当前未解决故障、已暂缓待唤醒故障、过去一班次新触发与高频噪音源，在「我的值班」Tab 随时只读可查。
  - 排班策略新增显式可配交班通知开关（默认关闭，用户自选是否推送、推送渠道与提前分钟数），由 Beat 幂等触发（防重发、零硬编码推送，零破坏性迁移）。
- **S21-03 · 平台自观测指标补全 + 超管运行健康面板 + 800 行软线瘦身**
  - 在 `backend/application/ops_views.py` 的 `/metrics` 补齐 Sprint 19 刷卡结果（`synced/skipped/expired/failed`）、通知重试与 4 平台长连接网关重连/在线态指标。
  - 系统管理新增平台超管只读「运行健康」视图，一屏展示 DB/Redis 延迟、`RawEvent` 积压/超时、4 平台 IM 长连接网关健康状态与卡片刷卡成功率（零硬编码域名，非超管严格 403）。
  - 按铁律 14 将刚过 800 行软线的 `backend/apps/notifications/dispatcher.py`（822 行）与 `backend/apps/pipeline/escalation_service.py`（804 行）拆回 800 行内并纳入 Gate 10 永久守卫。
- **S21-04（按需选配）· 高频可观测性告警源轻量补齐**
  - 在严守「不自研日志收集/APM 埋点」边界前提下，按真实使用需求基于 `BaseAlertAdapter` 契约轻量补齐 2–3 个高频开箱告警适配器（如 **Grafana Alerting**、**夜莺 Nightingale**、**Sentry**），每个独立单文件、零侵入业务层并自动纳入公共适配器契约测试与双语元数据。

---

## 十、开发者生态与 IaC 工具链（延期，未排期）

以下三项移出 V1.1。当有明确的客户交付场景、现有 OpenAPI 与插件无法充分解决问题、接口稳定且维护成本可评估时，再逐项排期。

- **`bubusentry` 官方 CLI**：基于 OpenAPI 3.0 规范封装的命令行工具，供 SRE 终端操作与 AI Agent Skill 调用。
- **官方 Go SDK（`bubusentry-go`）**：强类型客户端，覆盖告警、故障、值班、状态页与开放集成核心接口。
- **Terraform Provider（`terraform-provider-bubusentry`）**：面向中大型企业的基础设施即代码（IaC）能力，支持声明式管理协作空间、接入源、路由规则、值班表、静默策略与状态页。

---

## 十一、独立测试分支（fork）专项验收清单

> 以下全部为**实机环境、容器化部署、故障注入、浏览器端到端与样本基准测试事项**，统一在独立测试分支（fork）拉取 `main` 后执行验收，不在 `main` 主干混合测试环境改造。当前版本的发布验收仍按既定门槛执行。

- **QA-S14（Sprint 14 实机验收）**
  - 真实多进程 Worker 下验证 AI 自动研判配额/冷却并发占额锁、响应自动化显式步骤编辑与执行恢复、多入口归属防重（转派/作战室）。
- **QA-S15（Sprint 15 实机验收）**
  - 在 PostgreSQL + Redis + Celery 真实环境中执行 `incidents.0017_s15_topology_cross_team_policy` 迁移，实测静默到期/抑制解除后重新路由的 `decision-trace`。
  - 浏览器端用双路由样本（DBA + API）逐一验证拓扑关闭、`link_only`、`merge_keep_owner`、`merge_notify_both` 下预览与真实执行（故障数、双向时间线、IM 通知对象）的一致性。
  - 浏览器端在路由规则编辑页验证「历史样本回放对比」KPI 差值、样本明细与零落库无副作用。
- **QA-S16-BRAND（Sprint 16 品牌重塑与去 dvadmin/alerthub 化实机验收）**
  - 全新空库执行迁移与 `bootstrap_bubusentry` 初始化，确认表前缀为 `bubu_*` 且无任何 `dvadmin_` 残留。
  - 浏览器端全页面巡检：登录页、侧边栏展开/折叠 Logo、浏览器标签 Favicon/Title、状态页、IM 通知卡片、OpenAPI/MCP 文档全部为 `BubuSentry / 布布哨兵`，且 Console 零 `dvadmin` / `插件下无index.ts` 日志。
  - 全仓扫描校验无遗留 `dvadmin` / `alerthub` 代码与部署引用（历史审计/归档文档除外）。
- **QA-S17-ENV（多库与私有化交付全链路验收）**
  - 从空库验证 **PostgreSQL 15** 与 **MySQL 8** 全量迁移及初始化脚本。
  - 验证真实 Redis、独立 Celery Worker 与 Beat、Docker Compose、反向代理（HTTPS/自定义域名无硬编码 Origin）与浏览器端核心主链路（接入 → 降噪 → 路由 → 通知 → 认领 → 解决 → 复盘 → 状态页）。
  - 记录容量基线、积压恢复与数据库备份/恢复演练结果。
- **QA-S17-FAULT（Sprint 17 触达与并发故障注入验收）**
  - 使用固定时间与受控接收端验证排班、替班、日历、免打扰、升级阶梯组合及恢复/转派/升级并发竞态。
  - 故障注入验证「事务提交后入队中断」「Worker 执行中途崩溃」「外部接收端已受理但本地写回失败」三类场景的自动恢复、状态展示与人工核对闭环。
  - 真实企微/飞书/钉钉联调验证 War Room / ChatOps 与 Sprint 17.1 插件收敛：`channel_id` 租户隔离与角色鉴权、同群多故障显式 `INC-...` 消歧、跨渠道切换重置 `chat_id`、归档回推真实状态反馈、各渠道真实重试目标保真与 `notifications.0006` / `0007` 迁移验收。
- **QA-S18-EVAL（Sprint 18 AI 研判样本基准评测）**
  - 用已复盘历史故障脱敏样本集，横向对比研判采纳率、有效建议率、证据引用准确率、耗时与 Token 消耗。
  - 模拟工具不可用、超时、配额耗尽、未配置模型场景，验证降级边界与主响应链路零影响。
- **QA-S18.4（响应台抽屉化、AI 渐进披露与深色登录页浏览器 E2E 验收）**
  - 故障台（`incidents`）与实时告警台（`alerts`）：验证全宽列表展示、快捷认领/解决、点击行滑出 `<FocusDetailDrawer />`、`↑/↓` 键盘切单（输入框聚焦时不误触发）、`Esc` 关闭、告警抽屉内连续多选标签与实时命中条「查看结果 / 清空标签」、切路由离开自动收起抽屉（零跨页幽灵抽屉）、`?incident_id` / `?alert_id` 深链自动展开并滚动定位（关抽屉后保留列表选中高亮态与清理 `?incident_id`）、告警台标签分面折叠与 `< 768px` 窄屏全宽抽屉兜底。
  - AI 研判面板与研判库（`AiDiagnosisPanel` / `AiEvidenceReportCard` / `aiops/runs`）：验证「焦点结论 / 完整报告 / Markdown 原文」三态切换无重复渲染、三段式证据卡片 Markdown 解析（加粗/PromQL 行内代码/安全链接）、SRE Agent 多步工具轨迹与上下文快照二级抽屉按步折叠展开。
  - 登录页与全站双语/深浅主题：验证深色/浅色/跟随系统下原生深色布布登录背景与玻璃卡片高对比度、浏览器 Console 零 `vue-i18n` 编译报错与零未捕获异常。
- **QA-S18.5（去 FastCrud 化与系统权限极简化全模块复验清单 · 随 S18.5 实施后执行）**
  - **空库与多库基线**：在全新 PostgreSQL 15 / MySQL 8 空库执行 `migrate` + `bootstrap_bubusentry`，验证无 `MenuButton`/`MenuField`/`ApiWhiteList` 残留，超级管理员登录后无需任何手工按钮授权即可直接操作全部系统管理模块。
  - **两层权限边界实测**：分别使用「平台超管」「普通成员」「协作空间 `OWNER`/`ADMIN`/`MEMBER`/`VIEWER`」「Workspace API Key」登录/调用，逐一验证系统管理写接口、跨空间外键、角色不可越级及个人资料边界。
  - **系统管理 6 大原生重写模块浏览器端到端复验**（中英文双语 + 深浅双主题 + 服务端分页 + 双击编辑）：
    - `用户管理`：部门树联动、新建/编辑/启停/删除、服务端重置密码（界面与网络响应零密码明文/哈希）、Excel 导入不覆盖已有密码与性别往返、IM 身份覆盖/解绑后入站 `/ack` 立即失效；
    - `部门管理`：部门树 CRUD/排序、紧凑概览条（无性别饼图）、部门成员双击编辑、与协作空间按部门授权联动；
    - `角色管理`：角色 CRUD/双击编辑、成员绑定抽屉、与协作空间按角色批量授权联动；
    - `系统配置`：分组切换、敏感配置脱敏/留空保活/显式清空、非法重复键拦截、批量保存失败原子回滚零脏缓存、匿名初始化接口零凭证泄露；
    - `登录日志 / 操作日志`：筛选、分页、详情抽屉只读展示及审计日志敏感值递归脱敏；
    - `组织与身份源同步` & `个人中心`：目录同步写入用户/部门/外部身份与管理页实时一致，个人改密/通知偏好/免打扰/外部身份绑定正常；
    - `侧边栏与包体`：确认「菜单管理 / 列权限 / 接口白名单」冗余入口及 FastCrud 6 按钮黑条已彻底清除，页面刷新零权限闪烁。
- **QA-S18.6（架构门禁与重构后全链路重验 · 随 S18.6 实施后执行）**
  - **无外网私有化登录验证**：断开外网环境验证登录接口零 `ip.bubusentry.com` 外呼与零 5s 超时阻塞；显式配置 `BUBUSENTRY_IP_ANALYSIS_URL` 后按配置生效。
  - **多入口写操作一致性验证**：分别通过 Web 控制台、OpenAPI、工作流自动化、IM ChatOps 与 MCP Server 执行认领/解决/转派/关闭，核对状态流转、权限校验、评论策略与审计记录完全一致。
  - **全矩阵真实环境重验**：在真实 PostgreSQL 15 + MySQL 8 + Redis + 独立 Celery Worker/Beat + Playwright 浏览器中完整重跑核心链路（接入 → 降噪 → 路由 → 通知 → 认领 → 解决 → 复盘 → 状态页 + 系统管理 6 页）。
- **QA-S18.7（高影响度全仓模块化大重构回归清单 · 基线 `0347702 → 7b82f80`，涉及 193 文件）**
  - **重要声明**：`0347702..7b82f80` 涵盖 Sprint 18.6 + 18.7 全仓核心前后端模块化拆解（`+37,068 / -33,543` 行），属于**高影响度结构性变更**，此前在旧基线上的实机验收结论全部作废，测试分支必须基于最新 `main` 从零重跑全套验收。
  - **后端核心引擎与 Celery Worker/Beat 必测项**（PostgreSQL 15 + MySQL 8 + 真实 Redis + 独立 Worker/Beat）：
    - `pipeline`（`tasks.py` + `ingest/dispatch/escalation/maintenance_service.py`）：高并发接入去重、首波派发、多级升级阶梯与 Beat 断联兜底恢复、过期自动恢复与静默/抑制/心跳同步；
    - `incidents`（`service.py` + `routing_decision.py` + `outbound.py` + `commands.py`）：规则匹配与拓扑跨团队策略（`link_only` / `merge_keep_owner` / `merge_notify_both`）、路由 Dry-Run 与实发一致性、重开窗口、自动建群、认领/解决/转派/暂缓/合并写命令与 SSE 实时推送；
    - `workflows`（`engine.py` + `graph.py` + `actions.py`）：DAG 拓扑排序、条件分支、行内改级/加标签与异步外部动作执行/恢复；
    - `aiops`（`engine.py` + `context_builder.py` + `quota.py`）：五层上下文装配与脱敏、多进程并发配额/冷却占额锁、主备降级与 Agent 只读工具循环；
    - `statuspage`（`views.py` + `serializers.py` + `public_views.py` + `public_urls.py`）：通报草稿→发布确认门控、并发 `expected_revision` 冲突 409、撤回作废在途投递、人工核对 `resolve-delivery`、公开页/密码解锁/登录隔离/订阅与 RSS XML 输出；
    - `analytics`（`tasks.py` + `aggregation_service.py`）：Beat 定时周报/月报原子领取、过期租约回收与宽限期过期标记；
    - 34 处静默 `except: pass` 清理后的异常链路：确认错误日志有留痕且无未捕获异常穿透成 500。
  - **前端 16 个模块化重构页面真实浏览器 E2E 必测项**（中英文双语 + 深浅双主题 + 浏览器 Console 零 Vue/Runtime 报错）：
    - 响应台核心：`alerts`（分面/列表/抽屉/多选标签/处置弹窗/SSE）、`incidents`（列表/抽屉/作战室/状态页联动/时间线/拓扑/变更/相似）；
    - 治理与规则：`routing`（规则弹窗/历史回放抽屉）、`workflows`（DAG 画布/节点面板/属性检查器/试跑/执行详情）、`enrichments`（标签管理重命名弹窗/绑定告警抽屉只读隔离）、`oncall`（排班日历/轮换层/替班弹窗/升级策略）；
    - 平台与集成：`integrations`（接入目录/密钥横幅/表单/密钥轮换）、`notifications`（渠道/模板/日志/偏好）、`openplatform`（连接器/投递/API Key）、`identity`（身份源弹窗/同步日志与预览/登录策略）、`workspaces`（团队/成员/批量授权/告警策略）；
    - 复盘/拓扑/状态页/AI：`postmortems`（复盘编辑器/行动项/导出）、`topology`（侧栏/SVG 画布/节点边弹窗）、`statuspage`（组件/通报/订阅/投递核对抽屉）、`AiDiagnosisPanel` & `aiops/runs`（焦点/完整/原文三态切换、评测趋势表、公共 `AiToolTraceList` 二级抽屉）。
- **QA-S19（Sprint 19 全平台富交互 IM 卡片、作战室联动与策略配置实机验收）**
  - **四平台真实 IM 联调**（飞书 `feishu_ws`、企业微信 `wecom_app` + `wecom_aibot`、钉钉 `dingtalk_stream`、Slack `slack_app` Socket Mode & HTTP 双模）：
    - 卡片交互：验证按钮（认领/解决/拉起作战室/只读 AI 研判）与下拉选择器（暂缓/改级/转派，候选人严格限定当前空间 `MEMBER+`）在 IM 端点击后的权限校验（`VIEWER` 拦截、`MEMBER+` 执行）、审计时间线落库及跨入口（Web / OpenAPI / MCP / IM）原地刷新卡片一致性；
    - 止损与超窗语义：验证飞书撤回/超窗、企微应用 72h 单次 `response_code` 消耗与 `appchat` 跳过、钉钉 ActionCard 跳过与 404 超窗、Slack 删消息/归档频道均正确收敛为 `skipped` 或 `expired` 止损，绝不死循环重试；
    - 作战室动态联动与显式收录：验证转派/升级只增不踢补拉、结案防重复前缀改名、延迟自动归档及重开取消归档，以及表情回应（飞书 `PIN` / Slack `pushpin`）与显式引用/`@Bot` 收录至时间线或已有复盘改进项（普通群聊零误抓）。
  - **前端 E2E（中英文双语 + 深浅主题 + 1440px 主流屏）**：
    - 「协作空间 → 策略」Tab 下配置 `im_card_policy` 与 `warroom_policy`：验证只读角色按钮禁用、管理员增量保存实时影响新发卡片与作战室联动、切空间零串写；
    - 故障详情抽屉「作战室」Tab：验证 `scheduled_archive_at` 计划归档横幅、`card_receipts` 回执状态表（网络响应零 `response_code` 泄露）与「立即刷新卡片」按钮。
- **QA-S20（Sprint 20 配置可信度与响应台极速闭环实机验收 · 随 S20 实施后执行）**
  - **仿真与真实执行双轨对账**：使用同一批含富化/静默/抑制/拓扑归并/排班/个人免打扰的真实样本，在 PostgreSQL 15 / MySQL 8 下验证 `Pipeline Simulator` 预测的最终规则、负责人、通知对象、跳过原因及卡片预览与真实接入执行 100% 一致，且仿真全程零写库、零污染 SLA/MTTA 指标；同步验证渠道级 `change_window_minutes` 覆盖在首发、重试与主动刷新三处完全一致。
  - **配置体检与响应台 E2E**：验证停用渠道/空排班/7 天排班空窗/缺失 IM 身份绑定均能准确检出并一键跳转；验证故障台批量暂缓/批量转派联动原地刷卡与时间线；验证响应台快捷键在输入框聚焦时不误触发；验证 Saved Views 个人/空间权限分级与多租户隔离；验证从告警抽屉与 Top 噪音源一键预填新建静默/抑制/丢弃/路由规则及拆分后的静默页双语/深浅主题/双击编辑。
- **QA-S21（Sprint 21 On-Call 值班防漏与平台自观测实机验收 · 随 S21 实施后执行）**
  - **On-Call 覆盖率、`.ics` 与交班摘要**：验证未来 14 天排班空窗标红与日历一键替班闭环；验证 `.ics` 订阅链接使用无效/已轮换/已吊销 Token 时严格 401/403、有效 Token 仅导出本人排班且兼容主流日历客户端解析；验证交班摘要默认不外发、显式开启后在真实 Celery Beat 下按时幂等推送不重复。
  - **平台自观测与门禁**：验证 `/metrics` 暴露 S19 刷卡与 4 平台长连接指标；验证「运行健康」面板非超管 403、超管可实时观测队列积压与网关断线告警；若启用 S21-04 新增适配器，验证其 `dry_run`、Webhook 接入与双语目录展示全部通过。
