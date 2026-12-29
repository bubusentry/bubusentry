# BubuSentry V1.1 生产可靠性实测摘要卡片（README / 官网第二屏直贴版）

> 以下内容可直接用于 GitHub `README.md` 与产品官网主页第二屏；全部实机指标采集自 `main @ 5308e5a`（`2026-12-27 ~ 2026-12-28`）独立隔离容器环境，完整复现步骤、单机容量选型与诚实边界见 [生产可用性与故障恢复实测报告](./production-reliability-report-v1.1.md)。

---

## 中文版（可直接粘贴至 README / 中文官网）

### 生产可用性与故障恢复实测（BubuSentry V1.1 · `5308e5a`）

> 单机容器隔离实测（PostgreSQL 15.20 `4C/4G` · Redis 7 `2C/1G` · 独立多进程 API 与 Celery Worker / Beat，故障注入与风暴压测均 `CELERY_TASK_ALWAYS_EAGER=False`）

| 核心可靠性维度 | 实机验证结果 | 验证条件与边界 |
| :--- | :--- | :--- |
| **三源万级风暴降噪与秒级触达** | 接入 **`4,016 EPS`**（P95 `126.8 ms`），**`3.6s`** 全部首波通知送达，降噪率 **`99.95%`** | **100 并发**混发 **20,000 条** `Prometheus Alertmanager + 阿里云 CMS + Zabbix` 异构告警（6,700 请求全 `202`）；首条通知 **`0.89s`** 到达，200 指纹精确去重、10 服务三源跨源归并、严格 10 条通知（0 漏报 / 0 重复 / 0 抢跑摘要），全量排空 **`130.2s`**（持续消费 **`9,215 alerts/min`**） |
| **Redis 突然断联与自动恢复** | **断联期 `0` 丢单**，重启后 **`61.2s`** 末条通知送达 | 运行中强停 Redis，10/10 告警落盘 PG Outbox（`202`），重启后由真实 Beat 自动消费闭环（0 丢失、0 重复） |
| **Worker 中途 `kill -9` 强杀** | **`117.9s`** 自动租约回收接管，**`0` 条永久卡死** | 在途 `SENDING` 执行 `SIGKILL`，默认 60s 租约到期后 Beat 自动重派成功；至少一次投递携带相同 `X-BubuSentry-Delivery` 键，具备下游幂等去重条件 |
| **超时防轰炸 & 跨空间不阻塞** | **`UNKNOWN` 零盲重 / 零阻塞**；重试 **100% 一致、0 额外重派** | 读超时/504 精准标 `UNKNOWN`，单空间 105 条待核对零拖慢其他空间 Beat 恢复（`25.6s`）；直派与升级路径人工重试在途持租约防 Beat 与并发重复，跨 Beat 周期零二次重派 |
| **在途升级竞态 & Beat 自主调度** | 真在途认领/解决 **`0` 误升级**；**6 条** Beat 恢复链全闭环 | L2 已领取 `RUNNING` 未外发时人工处置即刻拦截（`skipped`）；滞留接入/升级/出站/状态页/工作流/心跳由真实 Beat 自然周期自主完成 |
| **私有化双库兼容 & 备份还原** | PG15 **`419/419`** · MySQL 8.0 **`419/419`**；样本还原 **`0.66s`** | 空库 110 项迁移与双库全量自动化回归（Eager 模式）；零 `localhost` 硬编码，关闭 IP 属地查询登录 `189 ms`；真实 Chrome 巡检 33 路由零 404/Console/5xx |

<sub>注：测试运行于 Linux ARM64 隔离容器（宿主机 16C/64G，DB/Redis 受容器资源硬限额隔离）；实际吞吐与恢复耗时随服务器 IOPS、Worker 并发度及租约巡检周期变化，外部 IM/短信/大模型限流不在平台单侧承诺范围内。详见 [完整实测报告](./production-reliability-report-v1.1.md)。</sub>

---

## English Version (Ready for GitHub README / Global Landing Page)

### Production Reliability & Fault-Recovery Benchmarks (BubuSentry V1.1 · `5308e5a`)

> Verified in isolated single-node containers (PostgreSQL 15.20 `4C/4GB`, Redis 7 `2C/1GB`, independent multi-process API & Celery Workers/Beat, `CELERY_TASK_ALWAYS_EAGER=False` across all storm & fault-injection runs).

| Reliability Dimension | Measured Result | Verified Scope & Boundaries |
| :--- | :--- | :--- |
| **20K 3-Source Alert Storm & Noise Reduction** | **`4,016 EPS`** ingest (P95 `126.8 ms`) · **`3.6s`** all initial alerts · **`99.95%`** noise reduction | **20,000** mixed `Prometheus Alertmanager + Aliyun CMS + Zabbix` alerts at **100 conc** (`6,700/6,700` HTTP `202`); 1st alert in **`0.89s`**, exact 200 deduped alerts → 10 cross-source incidents → strictly 10 notifications (`0` missed, `0` dupes, `0` preempted summaries); full 20K drain in **`130.2s`** (**`9,215 alerts/min`** sustained) |
| **Sudden Redis Outage & Recovery** | **`0` lost events** · **`61.2s`** to last recovered notification | Hard-stopped Redis mid-run; 10/10 events persisted to PG15 Outbox (`202`) and auto-drained by real Beat (`0` lost, `0` dupes) |
| **Worker Mid-Flight `kill -9`** | **`117.9s`** auto lease reclaim · **`0` stuck rows** | `SIGKILL` mid-`SENDING` (default 60s lease); Beat auto-reclaimed (`attempt 1→2`); At-Least-Once redelivery preserves identical `X-BubuSentry-Delivery` key for downstream idempotency |
| **Timeout Safety, Retry Lease & Isolation** | **`UNKNOWN` isolated (`0` starvation)** · **`0` extra Beat re-sends** | 105 older `UNKNOWN` rows in WS-A never block WS-B Beat recovery (`25.6s`); in-flight manual retry holds lease against Beat & duplicate clicks across direct/escalation paths (`[500, 200]` strictly); summary `504` audited honestly as `UNKNOWN` |
| **In-Flight Escalation Race & Real Beat** | **`0` false escalations** · **6** autonomous Beat recovery chains | Human ack/resolve while L2 is already `RUNNING` pre-send stops dispatch (`skipped`); 6 recovery/heartbeat chains autonomously driven by real Beat |
| **Dual-DB Parity & Sample Restore** | PG15 **`419/419`** · MySQL 8.0 **`419/419`** · **`0.66s`** sample `pg_restore` | Fresh 110 migrations & dual-DB automated `pytest` (eager mode); `189 ms` login without external IP lookup, custom non-`localhost` origin; real Chrome CDP sweep across 33 routes with `0` 404/Console/5xx |

<sub>Note: Executed in isolated Linux ARM64 containers (16C/64GB host with hard container quotas on DB/Redis); throughput and recovery timings depend on disk IOPS, worker concurrency, and lease/Beat intervals; third-party IM/SMS/LLM rate limits remain outside platform control. See the [Full Production Reliability Report](./production-reliability-report-v1.1.md).</sub>
