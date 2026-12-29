---
name: bubusentry-frontend-modular
description: Modular architecture and refactoring playbook for BubuSentry Vue 3 pages (Two Knives + Three Pitfalls). Use whenever creating a new multi-tab/multi-dialog Vue view, adding features to any `.vue` file over 800 lines, or splitting monolithic frontend pages while preserving race-condition locks, test hooks, modular i18n, and TypeScript baselines.
---

# BubuSentry 前端模块化开发与拆分指南（两把刀 + 三个坑）

本 Skill 落地 `AGENTS.md` 铁律第 14 条，配套 `tests/test_architecture_guardrails.py`（Gate 10 & Gate 11）与 `tests/test_frontend_r4_behavior.mjs` 共同执行。

## 1. 硬触发红线

- **新建页面**：只要页面包含 `>= 2` 个 `<el-tab-pane>` 或 `>= 2` 个独立 `<el-dialog>` / `<el-drawer>`，从第一天就按「瘦壳 `index.vue` + 同目录子组件」创建，禁止先堆单文件再说。
- **存量迭代**：任何 `.vue` 文件达到 **800 行**（或已列入 `LEGACY_VUE_LINE_BASELINE`）要加新功能时，**必须先拆出本次涉及的 Tab / 弹窗 / 抽屉**，再在新子组件中实现功能。
- **CI 棘轮上限**：新增 `.vue` 文件默认上限 **1,000 行**；存量大文件在 `LEGACY_VUE_LINE_BASELINE` 中锁死**只减不增**。

## 2. 两把刀：拆分顺序

### 第一把刀：先按 UI 视觉边界拆组件（低风险、高收益，优先做）
按「单文件职责单一」拆为同目录 PascalCase 组件：
1. **按 Tab 拆**：每个 `<el-tab-pane>` 对应一个 `*Tab.vue`（如 `NotificationChannelsTab.vue`、`WorkspaceMembersTab.vue`、`IncidentTimelineTab.vue`、`IncidentWarroomTab.vue`）。
2. **按重型抽屉/编辑器拆**：独立表单抽屉、Dry-Run 预览、执行明细拆为 `*Drawer.vue` / `*Dialog.vue`（如 `WorkflowEditorDrawer.vue`、`StatusPageDeliveryDrawer.vue`、`OnCallLayerDialog.vue`）。
3. **按高密工作台区域拆**：筛选栏、侧边栏、操作弹窗组各自成组件（如 `AlertFilterBar.vue`、`AlertFacetsSidebar.vue`、`AlertActionDialogs.vue`、`IncidentActionDialogs.vue`）。
4. **`index.vue` 壳的职责**：只保留工作区切换监听（`workspaceStore.activeWorkspaceId`）、跨 Tab 共享数据池（如 `teams` / `channels` / `members` / `orgDirectory`）、路由 Tab 绑定（`useRouteTab`）与页面头部操作按钮。

### 第二把刀：再按状态复杂度抽 Composable（按需做，不过度抽象）
- 当某个页面壳剥离完 UI 子组件后 `<script setup>` 仍超 **700 行**，或存在跨页面复用的轮询/流式订阅/分页逻辑时，再提取 `useXxx.ts` Composable（参考 `useAlertStream.ts`、`useRouteTab.ts`）。
- 仅单页私有的 CRUD 表单状态**直接放进对应 `*Tab.vue` / `*Dialog.vue` 内部**，不要把简单表单状态拆成无意义的 Composable 文件。

## 3. 三个坑：拆分必查清单

### 坑 1：严禁拆散同一异步事务的竞态锁（`gen` 计数器）
- 切换工作区、切换状态页、远程搜索下拉等场景依赖递增代次锁（如 `detailFetchGen`、`pageScopeGen`、`compSearchGen`、`workspacePoolGen`）防旧请求回写。
- **规则**：`gen` 计数器必须保留在触发范围切换的父壳中；若子组件发起异步请求（如抽屉或 Tab 内加载详情），通过只读 getter prop（如 `:get-page-scope-gen="() => pageScopeGen"`）读取并校验代次，切页时由父壳统一递增并调用子组件 `defineExpose` 的 `reset()` 方法清空残留状态。

### 坑 2：拆分前先查全仓静态与行为测试锚点
- 动手前必须先搜索 `tests/test_frontend_r4_behavior.mjs`、`tests/test_review_r*.py`、`tests/test_architecture_guardrails.py` 对目标文件的引用。
- 凡测试直接检查的关键标识符（如 `loadAlertDetailTabs`、`<FocusDetailDrawer`、`warroomEligibleChannels`、`resetSelectedPageCaches`、`resetWorkspacePools`、`workspaceStore.isPlatformSuperuser` 等）：
  - 属于跨模块契约或壳层协调的，保留在 `index.vue` 并通过 props 下传；
  - 确实迁入子组件的纯子 Tab 函数，同步更新测试读取的目标子组件路径，**严禁删减或弱化原有行为断言**。

### 坑 3：状态所有权清晰，避免无意义的 `v-model` 透传地狱
- **子组件自治**：只属于某个 Tab 或弹窗的 `dialogVisible`、`form`、`saving`、`editingId`、局部搜索框，优先内聚在子组件内部，完成后通过 `@refresh` / `@saved` 通知父壳，父壳需要触发弹窗时用 `defineExpose({ openCreate })`。
- **父壳统一管理**：多个 Tab 共享的字典/实体列表（如 `channels`、`teams`、`members`、`schedules`）、URL 路由查询参数（`route.query`）由父壳持有并单向 `props` 下传。
- **国际化与样式零漂移**：新子组件同样必须 100% 使用 `useI18n()` 与 `message.bubu.*` 词条（零 `isEn ?` 三元、零硬编码中文），并将该区域独有的 `scoped` CSS 一并迁入子组件，顺手清理父壳遗留死样式与无用 `import`。

### 坑 4：弹窗 / 抽屉异步编辑状态机的四条硬不变量
凡含远端拉取、保存、发布或凭证轮换的弹窗/抽屉，必须以统一状态机落盘，**禁止按单个按钮或单个报错堆叠局部 `if`**：
1. **同步清理 + 关窗前取值**：通过 `watch(visible, ..., { flush: 'sync' })`、`close()`、`resetWorkspaceState()` 在关闭/切换/重开时立即清空表单草稿、加载态与提交资格；跳转或向外 `emit` 表单字段（如 `channelId`）时，**必须先捕获有效值再置 `visible = false`**。
2. **加载就绪双拦截**：依赖远端配置/字典的弹窗，仅当当前 `(workspaceId, scopeGen, sessionSeq)` 的全部前置请求**均成功返回**后才置 `loaded = true`；加载中或失败时清空草稿、提示重试，且 **UI 按钮 `:disabled` 与提交函数入口双拦截**。
3. **增量 PATCH + 零无改动写入**：编辑表单保存基于规范化基线快照 `baseline` 逐字段 diff；无改动时**零 PATCH 请求**，缺基线时阻止提交，严禁为了凑请求或迁就旧测试回传未编辑字段。
4. **复合写操作按归属字段集合并 + 脏字段不被回包覆盖**：保存、发布、刷新草稿等不同写操作各自只更新自己**明确归属的字段集**与按字段基线代次（`fieldBaselineSeq[key]`），**绝不以未改写字段的客户端发起顺序代替服务端提交顺序**；在途兄弟写操作存在时不让回显字段互相覆写；本地未提交的脏字段绝不被任何非授权回包抹掉。

## 4. 每次拆分后的强制验证闭环

拆分完成后必须依次跑通以下 4 项检查（缺一不可）：

```bash
# 1. 前端行为、模块化 i18n、零硬编码中文、零 FastCrud 守卫
node tests/test_frontend_r4_behavior.mjs

# 2. TypeScript 零诊断门禁（必须严格 0 条诊断）
cd web && ./node_modules/.bin/tsc --noEmit --pretty false

# 3. 生产 Vite 构建
cd web && npm run build

# 4. 架构门禁 + 相关回归测试
pytest -q tests/test_architecture_guardrails.py tests/test_review_r3_fixes.py
```

如本次把某个存量超线文件拆短了，顺手把 `tests/test_architecture_guardrails.py` 中 `LEGACY_VUE_LINE_BASELINE` 的数字往下调紧（锁住成果，只减不增）。
