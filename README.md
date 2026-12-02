# 基于 PostgreSQL 行锁与乐观锁的高并发选课系统设计与压测分析

这是高级数据库系统课程的项目。系统包括选课防超卖、候补与退课自动晋升、课表冲突检测、教务管理和统计报表。实验比较的是 PostgreSQL 的并发控制方式、事务隔离级别和索引，对正确性和性能各有什么影响。

技术栈：FastAPI、Vue 3、PostgreSQL 16，Redis 和 k6 可选。目前五个人负责的模块都已实现，前端、后端、数据库已经能一起运行。

## 快速开始

### macOS / Linux：一键启动

需要提前安装 PostgreSQL 16、Python 3.12 以上版本和 Node.js 20 以上版本，不需要 Docker。

```bash
brew install postgresql@16 node   # 首次安装
brew services start postgresql@16

bash scripts/dev-up.sh            # 启动
bash scripts/dev-up.sh --reset    # 删库重建，恢复种子数据后再启动
```

脚本第一次运行时会做这些事：创建 `course_select` 库，导入表结构和种子数据（2000 名学生、200 个教学班）；创建后端虚拟环境并安装依赖；生成 `backend/.env`，其中的 JWT 密钥是随机生成的；安装前端依赖；最后打开选课开关。以后再运行，几秒钟就能启动。在终端按 Ctrl+C，前后端一起停止。

| 地址 | 说明 |
| --- | --- |
| http://127.0.0.1:5173 | 前端 |
| http://127.0.0.1:8000/docs | 后端接口文档（Swagger） |

| 角色 | 账号 | 密码 |
| --- | --- | --- |
| 学生 | `S0001` ~ `S2000` | `Passw0rd!` |
| 管理员 | `admin` | `Passw0rd!` |

可选的环境变量：`ENROLLMENT_STRATEGY=V1 bash scripts/dev-up.sh` 用来指定并发策略，`DB_NAME`、`DB_USER`、`PG_PORT` 用来覆盖数据库配置。

### Windows：手动启动

在仓库根目录的 PowerShell 里执行。下面假设本机 PostgreSQL 16 有一个 `cs` 角色，并且允许本地连接。

```powershell
# 1. 数据库（首次）
psql -U cs -d postgres -c "CREATE DATABASE course_select"
psql -U cs -d course_select -f sql/01_schema.sql
psql -U cs -d course_select -f sql/02_seed.sql
psql -U cs -d course_select -c "UPDATE system_config SET value='true' WHERE key='selection_open'"

# 2. 后端（首次需建虚拟环境并安装依赖）
py -3.12 -m venv backend\.venv
.\backend\.venv\Scripts\python.exe -m pip install -e "./backend[test]"
Copy-Item backend\.env.example backend\.env   # 编辑 DATABASE_URL，JWT_SECRET 填至少 32 字节的随机串
cd backend; .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000

# 3. 前端（另开一个终端）
cd frontend; npm ci; npm run dev
```

不连接后端、只看前端页面的话，可以运行 `cd frontend && npm run dev:mock`，前端会使用 MSW 拦截请求返回的演示数据，详见 [frontend/README.md](frontend/README.md)。

## 可以试的操作

1. 用学生账号登录，在选课大厅选一门课，返回 201，然后去每周课表里查看。
2. 选一门和已选课程时间重叠的课，返回 409，提示与哪门课冲突。
3. 选一门满员的课，返回 202，进入候补队列，"候补队列"页面会显示排位。
4. 让占着名额的同学退课，候补队首会自动补进。在"我的课程"里能看到这门课，教学班名单里这名学生的来源显示为 `PROMOTED`。
5. 用管理员账号登录，在"教务统计"里查看全局概览、热门课程、选课趋势和对账结果。

切换防超卖策略（只在 `ENV=dev` 下可用，只对当前进程生效）：

```bash
curl -X POST http://127.0.0.1:8000/api/v1/dev/strategy/V1   # V0 / V1 / V2 / V3
curl -X POST http://127.0.0.1:8000/api/v1/dev/selection/open
```

登录接口有限流：同一 IP 每分钟最多 5 次，频繁切换账号时会看到 429，等一分钟即可。学生的写请求限制为每人每秒 5 次。

## 测试

```bash
cd backend
source .venv/bin/activate        # Windows：.\.venv\Scripts\Activate.ps1
export TEST_DATABASE_URL="postgresql+asyncpg://cs@localhost:5432/course_select_test"
pytest -q                        # 预期 37 passed
```

测试会在测试库里为每个测试新建一个独立 schema，用完删除，不影响 `course_select` 里的数据。没有设置 `TEST_DATABASE_URL` 时，只运行不需要数据库的测试，其余标记为 skipped。前端的检查命令是 `cd frontend && npm run build`（包含 vue-tsc 类型检查）。

改了后端路由之后，需要重新生成接口契约快照：`cd backend && python -m app.openapi_contract`。`tests/test_contract.py` 会检查快照和代码是否一致。

## 五人分工与完成情况

| 代号 | 成员 | 负责内容 | 状态 |
| --- | --- | --- | --- |
| A | 王明磊 | 选课并发策略 V0–V3、退课与候补晋升、课表冲突检测、选课接口、`/dev` 压测开关、并发测试 | ✅ |
| B | 李嘉桐 | 表结构、种子与重置脚本、Docker Compose（PG + Redis）、CI、k6 脚本、对账 SQL | ✅ |
| C | 汪凯乐 | 接口契约、鉴权与限流、错误处理、课程浏览、`/me/*` 查询、教务管理接口 | ✅ |
| D | 杨帆 | 登录、选课大厅、选课单、我的课程、候补、课表、学业概览和管理端页面 | ✅ |
| E | 胡河 | 公共组件、统计接口与看板、对账展示 | ✅ |

每周任务、模块归属和交付节点见[分工与排期](docs/03_五人分工与排期.md)。

## 选课核心（A）

| 策略 | 实现 | 并发下的表现 |
| --- | --- | --- |
| V0 | 先读再判断再写，判断与写之间不加锁（对照组） | 应用层的容量判断会失效，超出容量的写入撞上 `CHECK` 约束后回滚，返回 500 |
| V1 | `SELECT ... FOR UPDATE` 行锁 | 不超卖；请求排队等锁，延迟最高 |
| V2 | 版本号 CAS，失败后指数退避重试 3 次 | 不超卖；热点行上重试次数会被打满，返回大量 409 `OPTIMISTIC_CONFLICT` |
| V3 | `UPDATE ... WHERE enrolled_count < capacity`（生产默认） | 不超卖、无需重试，吞吐最高 |

退课和候补晋升在同一个事务里完成，加锁顺序固定为先 `sections`，后 `enrollments`、`waitlist_entries`。如果候补队首此时和自己的已选课程时间冲突，就把它标记为 `CANCELLED` 并写入审计，名额顺延给下一位。每次选课、退课和晋升都会写 `audit_log`，统计趋势和名单来源都依赖这些记录。

本地实测（PostgreSQL 16，经过 uvicorn 的真实 HTTP 请求，300 名学生并发抢一个容量 60 的教学班）：

| 策略 | 成功 | 结果分布 | P50 | 吞吐 | 超卖 / 对账违规 |
| --- | --- | --- | --- | --- | --- |
| V0 | 60 | 236 个 202，4 个 500（被 CHECK 拦下） | 660 ms | 301 req/s | 0 / 0 |
| V1 | 60 | 240 个 202 | 787 ms | 194 req/s | 0 / 0 |
| V2 | 60 | 74 个 202，166 个 409 | 771 ms | 280 req/s | 0 / 0 |
| V3 | 60 | 240 个 202 | 483 ms | 363 req/s | 0 / 0 |

这组数字用的是默认连接池（5 个连接，另可溢出 10 个），所以绝对延迟偏高。写正式报告时，请用调大连接池后的 k6 数据。

## 数据库实验

- 比较 V0–V3 四种策略的正确性、吞吐和错误分布。
- 对比 `READ COMMITTED`、`REPEATABLE READ` 和 `SERIALIZABLE` 三种隔离级别下的超卖、锁等待、事务失败（40001）和重试。后端通过 `DATABASE_ISOLATION` 配置隔离级别。
- 用 k6 记录 QPS、P95/P99 延迟和错误分布，用 `bench/reconcile.sql` 检查超卖、重复选课和计数偏差。
- 用 `EXPLAIN (ANALYZE, BUFFERS)` 对比索引优化前后的查询计划。基线表结构里故意没有建 `idx_enrollments_section_status`，留给这个实验。

## 已知问题

- **k6 登录会被限流**：`bench/k6_grab.js` 在 setup 阶段从同一 IP 登录 500 个账号，从第 6 次开始返回 429。正式压测前，B 和 C 需要商定方案，比如预生成测试 token，或者压测环境放宽登录限流。
- **数据库连接池偏小**：`backend/app/db/session.py` 用的是 SQLAlchemy 默认连接池。高并发压测前，建议按技术设计文档调到 `pool_size=50`。
- **`ENROLLMENT_STRATEGY` 不会从 `backend/.env` 读取**：只有设成进程的环境变量（`dev-up.sh` 和 Compose 都会这样设置）或调用 `/dev/strategy/{name}` 才生效。
- **Docker 全栈模式还不能用**：`docker-compose.yml` 里 `--profile full` 需要的 `backend/Dockerfile` 和 `frontend/Dockerfile` 还没写。目前 `docker compose up -d` 只能启动 PostgreSQL 和 Redis。

## 文件索引

| 文件 | 内容 |
| --- | --- |
| [技术设计](docs/01_技术设计文档.md) | 系统架构、数据库约束、并发策略、隔离级别实验与压测方案 |
| [接口设计](docs/02_接口设计.md) | API 路径、请求与响应、错误码、权限矩阵 |
| [Git 与 PR 协作](docs/04_协作规范_Git与PR.md) | 分支命名、提交流程和代码审查 |
| [`scripts/dev-up.sh`](scripts/dev-up.sh) | macOS / Linux 一键启动 |
| [`backend/`](backend/README.md) | FastAPI 后端；选课核心在 `app/services/` 和 `app/routers/enrollments.py` |
| [`frontend/`](frontend/README.md) | Vue 3 前端 |
| [`sql/`](sql/) | 建表、种子数据、压测轮次重置脚本 |
| [`bench/k6_grab.js`](bench/k6_grab.js)、[`bench/k6_browse.js`](bench/k6_browse.js) | 抢课与课程浏览压测 |
| [`bench/reconcile.sql`](bench/reconcile.sql) | 压测后的数据对账 |

## 提交流程

从 `main` 新建功能分支，把改动推送到同一仓库，再提 Pull Request 合入 `main`。接口字段或错误码有变化时，要同步更新接口文档，并通知相关成员。
