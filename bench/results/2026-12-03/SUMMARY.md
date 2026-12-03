# 压测与 EXPLAIN 索引优化实验报告（2026-12-03）

> 本文件由自动化脚本 `bench/run_matrix.sh` 与 `bench/run_explain.sh` 实测产出，全部原始 JSON 与执行计划均保存在同目录 `bench/results/2026-12-03/` 下，支持一键复现。

## 1. 实验环境与基线信息

- **代码基线**：基于 `origin/exp/integration-20261202`（含全栈 Docker/Nginx 与 Alembic 迁移，commit `15dbfc7`）
- **运行栈**：Docker Compose 单机环境（`postgres:16-alpine` `max_connections=200` + `pg_stat_statements`、`redis:7-alpine`、FastAPI + uvicorn `API_WORKERS=2`、`grafana/k6` 独立容器经 Compose 内网直连 `http://api:8000` 绕开 Nginx）
- **种子数据集**：1 管理员 + 2000 学生（`S0001~S2000`）+ 200 门课 + 200 个教学班（`section_id=1` 容量 `60`）+ 300 条上课时间段
- **S1 抢课负载**：`MODE=burst`，`STUDENTS=200` 名不同学生在同一时刻并发请求 `POST /api/v1/enrollments`（`section_id=1`, `allow_waitlist=true`），每轮前执行 `sql/03_reset.sql` 重置数据，每轮后执行 `bench/reconcile.sql` 对账
- **S2 浏览负载**：`VUS=100`，持续 `30s`，循环请求 `GET /api/v1/sections?term=2026-FALL&page=1&size=20`，对比开启与关闭 Redis 缓存

---

## 2. S1 抢课并发矩阵实测结果（V0–V3 × 三种隔离级别）

| 策略 × 隔离级别 | 总请求 | 吞吐 (req/s) | 201 选课成功 | 202 进入候补 | 409 冲突 (其中 `40001`) | 5xx 错误 | Avg (ms) | P95 (ms) | P99 (ms) | 对账结果 (`reconcile.sql`) |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |
| **V0 朴素 × RC** | 200 | 255.2 | 60 | 111 | 0 (0) | **29** | 557.9 | 727.6 | 747.3 | 0 异常（DB `CHECK` 约束兜底） |
| **V0 朴素 × RR** | 200 | 317.8 | 21 | 0 | 179 (**179**) | 0 | 448.5 | 589.8 | 618.0 | 0 异常 |
| **V0 朴素 × SERIALIZABLE** | 200 | 279.1 | 12 | 0 | 188 (**188**) | 0 | 530.6 | 658.4 | 677.3 | 0 异常 |
| **V1 悲观锁 × RC** | 200 | 251.0 | **60** | **140** | 0 (0) | 0 | 536.9 | 746.2 | 770.2 | 0 异常（精确 60+140） |
| **V1 悲观锁 × RR** | 200 | 398.6 | 10 | 0 | 190 (**190**) | 0 | 359.9 | 460.9 | 478.4 | 0 异常 |
| **V2 乐观锁 × RC** | 200 | 263.1 | 34 | 0 | **166** (0) | 0 | 570.8 | 712.0 | 718.4 | 0 异常（重试风暴，名额未满） |
| **V2 乐观锁 × RR** | 200 | 440.0 | 12 | 0 | 188 (**188**) | 0 | 305.3 | 386.6 | 400.8 | 0 异常 |
| **V3 原子更新 × RC（生产推荐）** | 200 | **266.8** | **60** | **140** | **0 (0)** | **0** | **519.4** | **694.3** | **731.7** | 0 异常（精确 60+140） |
| **V3 原子更新 × SERIALIZABLE** | 200 | 470.8 | 10 | 0 | 190 (**190**) | 0 | 296.0 | 365.6 | 397.6 | 0 异常 |

### 核心结论分析

1. **V0 朴素实现（对照组）**：
   - 在默认 `READ COMMITTED` 下，29 个请求在“读 `enrolled_count < capacity`”与“`UPDATE` 计数 +1”的竞态窗口内同时放行，最终撞上数据库 `CHECK (enrolled_count <= capacity)` 兜底约束触发 **29 次 500 报错**（若无该约束将直接导致 29 人超卖）；且这 29 名学生未能正常进入候补队列。
   - 切换为 `REPEATABLE READ` / `SERIALIZABLE` 后，**同一段有竞态缺陷的 V0 代码不再产生 5xx 或超卖**，全部冲突被 PostgreSQL 隔离级别拦截并转化为可重试的 `SQLSTATE 40001`（179 次 / 188 次），证明高隔离级别具备防御性语义，但代价是热点写入成功率大幅下降（仅 21 / 12 人抢到）。
2. **V1 悲观锁（`SELECT ... FOR UPDATE`）**：
   - 在 `READ COMMITTED` 下 100% 精确分配（60 成功 + 140 候补，0 报错），但行锁持续时间覆盖应用层往返，排队延迟最高（P95 746.2 ms、P99 770.2 ms），在 `pg_stat_statements` 统计中 `SELECT capacity, enrolled_count FROM sections WHERE id = $1 FOR UPDATE` 累计耗时居首（23.17 s）。
3. **V2 乐观锁（`version` CAS + 重试）**：
   - 热点单行争抢场景下的典型**反面教材**：在 `READ COMMITTED` 下出现严重“重试风暴”，166 个请求耗尽重试上限返回 `409 OPTIMISTIC_CONFLICT`，连 60 个名额都只抢到 34 个，说明乐观锁适用于读多写少场景，不适合热门课程抢课。
4. **V3 原子条件更新（生产首选）**：
   - 在 `READ COMMITTED` 下以单条 `UPDATE sections SET enrolled_count = enrolled_count + 1 ... WHERE id = $1 AND enrolled_count < capacity RETURNING id` 将临界区压缩到最短，**200 个请求 100% 确定性处理（60 成功 + 140 候补，0 报错、0 重试）**，且在 RC 有效完成全部业务的方案中吞吐最高（266.8 req/s）、平均及尾延迟均优于 V1。
5. **隔离级别取舍**：
   - 在 `REPEATABLE READ` 与 `SERIALIZABLE` 下，PostgreSQL 对热点行并发修改会直接抛出 `40001 serialization_failure`（179~190 次），虽然快失败让单请求平均耗时看似更低，但**业务有效成功率暴跌至 5%~10%**。因此生产选课应坚持 **`V3 原子条件更新 + READ COMMITTED`**，由数据库 `CHECK` 与部分唯一索引兜底。
6. **数据一致性与缓存命中率**：
   - 全部 9 组对账脚本 `bench/reconcile.sql` 均返回 **0 行异常**（`enrolled_count == actual` 恒成立，超卖数 = 0，重复选课 = 0），PostgreSQL 缓冲区命中率维持在 **99.94%–99.95%**。

---

## 3. S2 课程浏览压测：Redis 缓存开关对照（100 VU × 30s）

| 配置 | 总请求数 | 200 成功 | 5xx | Avg 延迟 (ms) | P95 延迟 (ms) | Max 延迟 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **关闭 Redis 缓存（直查 PG）** | 1474 | 1474 | 0 | 81.16 | 1112.11 | 1156.14 |
| **开启 Redis 缓存（5s TTL）** | 1542 | 1542 | 0 | **19.47** | **219.42** | **241.47** |
| **优化幅度** | +4.6% | — | — | **-76.0%（快 4.17×）** | **-80.3%（快 5.07×）** | **-79.1%** |

> 结论：开启 5 秒 TTL 的列表查询缓存后，平均延迟下降 76.0%，P95 尾延迟从 1112.11 ms 降至 219.42 ms（提速 5 倍以上），且严格遵守“只缓存课程列表、不缓存扣减名额”的原则，不影响写路径正确性。

---

## 4. `EXPLAIN (ANALYZE, BUFFERS)` 索引优化前后对比实验

实验在 100,000 条 `enrollments`（含 `ACTIVE` 与 `DROPPED`）和 192,500 条 `audit_log` 的可复现数据集上，对比 Alembic 基线版本 `0001_initial_schema` 与优化迁移版本 `0002_add_perf_indexes`（新增 `idx_enrollments_section_status`、`idx_sections_term_hot`、`idx_courses_dept_archived`、`idx_enrollments_student_status`）：

| 查询场景 | 优化前计划与指标 (`0001`) | 优化后计划与指标 (`0002`) | 变化与原理分析 |
| --- | --- | --- | --- |
| **Q1：教学班 1 的 ACTIVE 班级名单**（`WHERE e.section_id = 1 AND e.status = 'ACTIVE'`） | 扫描 `uq_enrollments_active (student_id, section_id)`（非前导列扫描）<br>`enrollments` 节点：**0.280 ms**，**36 buffers**，cost `278.86`<br>总耗时：**0.813 ms**（81 buffers） | 命中新索引 **`idx_enrollments_section_status (section_id, status)`**<br>`enrollments` 节点：**0.029 ms**，**6 buffers**，cost `73.80`<br>总耗时：**0.486 ms**（51 buffers） | **`enrollments` 索引扫描提速 9.7×，页读取减少 83.3%**，总查询耗时下降 40.2%。验证了组合索引**最左前缀原则**：原有 `(student_id, section_id)` 无法高效支持按 `section_id` 定位，必须补建以 `section_id` 为前导列的索引。 |
| **Q2：按学期 + 院系查未满热门教学班**（`courses`/`sections` 各 200 行） | `Seq Scan` on `sections`（9 pages）& `courses`（3 pages）<br>总耗时：0.163 ms（15 buffers） | 仍选 `Seq Scan`（15 buffers）<br>总耗时：0.100 ms | 表体量仅 3~9 个数据页，PostgreSQL 代价优化器（CBO）判断全表顺序扫比索引随机回表成本更低。说明**索引并非建了就一定会走，小表场景 CBO 会主动规避索引开销**。 |
| **Q3：学生 2 的已选有效课程**（`WHERE e.student_id = 2 AND e.status = 'ACTIVE'`） | 命中基线部分唯一索引 `uq_enrollments_active`（前导列为 `student_id` 且谓词 `WHERE status='ACTIVE'`）<br>总耗时：0.149 ms（17 buffers） | 继续命中 `uq_enrollments_active`<br>总耗时：0.084 ms（14 buffers） | 基线部分唯一索引 `uq_enrollments_active` 同时起到了“防重复选课约束 + 按学生查已选课程加速”的双重作用，无需额外扫描历史 `DROPPED` 行。 |

---

## 5. 原始数据文件索引

- 抢课 9 组 k6 指标 JSON：`grab_<V0|V1|V2|V3>_<READ_COMMITTED|REPEATABLE_READ|SERIALIZABLE>.json`
- 抢课 9 组数据库对账与命中率快照：`grab_*_db.txt`
- 浏览缓存对照 JSON：`browse_redis_on.json`、`browse_redis_off.json`
- 压测期间真实 `pg_stat_statements` TOP-10：`bench_pg_stat_statements.txt`
- 索引优化前后完整 `EXPLAIN (ANALYZE, BUFFERS)` 与慢查询：`explain_before.txt`、`explain_after.txt`、`slow_queries.txt`
