#!/usr/bin/env bash
# ============================================================
# 本地一键启动（macOS + Homebrew PostgreSQL，无需 Docker）
#
#   bash scripts/dev-up.sh            # 启动（首次自动建库、装依赖）
#   bash scripts/dev-up.sh --reset    # 删库重建（恢复种子数据）后启动
#
# 启动后访问 http://127.0.0.1:5173
#   学生 S0001 / Passw0rd!      管理员 admin / Passw0rd!
# Ctrl+C 同时停止前后端。
# ============================================================
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DB_NAME="${DB_NAME:-course_select}"
DB_USER="${DB_USER:-cs}"
PG_HOST="${PG_HOST:-localhost}"
PG_PORT="${PG_PORT:-5432}"
API_PORT=8000
WEB_PORT=5173
RESET=0
[[ "${1:-}" == "--reset" ]] && RESET=1

say()  { printf "\033[1;34m==>\033[0m %s\n" "$*"; }
fail() { printf "\033[1;31m✘ %s\033[0m\n" "$*" >&2; exit 1; }

# ---------- 0. 依赖检查 ----------
[[ -d /opt/homebrew/opt/postgresql@16/bin ]] && export PATH="/opt/homebrew/opt/postgresql@16/bin:${PATH}"
command -v psql >/dev/null || fail "找不到 psql。先执行：brew install postgresql@16 && brew services start postgresql@16"
command -v node >/dev/null && command -v npm >/dev/null || fail "找不到 Node.js。先执行：brew install node"

PY=""
for c in python3.13 python3.12 python3 python; do
  if command -v "${c}" >/dev/null && "${c}" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)' 2>/dev/null; then
    PY="${c}"; break
  fi
done
[[ -n "${PY}" ]] || fail "需要 Python 3.12+。可执行：brew install python@3.12"

for p in ${API_PORT} ${WEB_PORT}; do
  if lsof -nP -iTCP:${p} -sTCP:LISTEN >/dev/null 2>&1; then
    fail "端口 ${p} 已被占用（上次没关掉？）。查看：lsof -nP -iTCP:${p} -sTCP:LISTEN，然后 kill 对应 PID"
  fi
done

# ---------- 1. 数据库 ----------
say "检查 PostgreSQL（${PG_HOST}:${PG_PORT}）"
pg_isready -h "${PG_HOST}" -p "${PG_PORT}" >/dev/null 2>&1 || {
  say "PostgreSQL 未运行，尝试 brew services start postgresql@16"
  brew services start postgresql@16 >/dev/null
  for _ in $(seq 1 20); do pg_isready -h "${PG_HOST}" -p "${PG_PORT}" >/dev/null 2>&1 && break; sleep 0.5; done
  pg_isready -h "${PG_HOST}" -p "${PG_PORT}" >/dev/null 2>&1 || fail "PostgreSQL 启动失败"
}
PSQL=(psql -h "${PG_HOST}" -p "${PG_PORT}" -v ON_ERROR_STOP=1 -q)
if ! "${PSQL[@]}" -d postgres -tAc "SELECT 1 FROM pg_roles WHERE rolname='${DB_USER}'" | grep -q 1; then
  say "创建数据库角色 ${DB_USER}"
  createuser -h "${PG_HOST}" -p "${PG_PORT}" -s "${DB_USER}"
fi
PSQL+=(-U "${DB_USER}")

if [[ ${RESET} == 1 ]]; then
  say "--reset：删除数据库 ${DB_NAME}"
  "${PSQL[@]}" -d postgres -c "DROP DATABASE IF EXISTS ${DB_NAME} WITH (FORCE)"
fi
if ! "${PSQL[@]}" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${DB_NAME}'" | grep -q 1; then
  say "创建数据库 ${DB_NAME} 并导入表结构与种子数据（2000 名学生 / 200 个教学班）"
  "${PSQL[@]}" -d postgres -c "CREATE DATABASE ${DB_NAME} OWNER ${DB_USER}"
  "${PSQL[@]}" -d "${DB_NAME}" -f "${ROOT}/sql/01_schema.sql"
  "${PSQL[@]}" -d "${DB_NAME}" -f "${ROOT}/sql/02_seed.sql"
fi
# 演示用：打开选课开关（种子默认关闭，关闭时选课返回 423）
"${PSQL[@]}" -d "${DB_NAME}" -c "UPDATE system_config SET value = 'true' WHERE key = 'selection_open'"

# ---------- 2. 后端 ----------
cd "${ROOT}/backend"
if [[ ! -x .venv/bin/python ]]; then
  say "创建后端虚拟环境（$("${PY}" --version)）"
  "${PY}" -m venv .venv
fi
if [[ ! -f .venv/.deps-installed ]] || [[ pyproject.toml -nt .venv/.deps-installed ]]; then
  say "安装后端依赖"
  .venv/bin/python -m pip install -q --upgrade pip
  .venv/bin/python -m pip install -q -e ".[test]"
  touch .venv/.deps-installed
fi
if [[ ! -f .env ]]; then
  say "生成 backend/.env"
  cat > .env <<EOF
DATABASE_URL=postgresql+asyncpg://${DB_USER}@${PG_HOST}:${PG_PORT}/${DB_NAME}
DATABASE_ISOLATION=READ_COMMITTED
JWT_SECRET=$(openssl rand -hex 32)
ENV=dev
EOF
fi

# ---------- 3. 前端 ----------
cd "${ROOT}/frontend"
if [[ ! -d node_modules ]] || [[ package-lock.json -nt node_modules ]]; then
  say "安装前端依赖（首次约 1 分钟）"
  npm ci --no-audit --no-fund
fi

# ---------- 4. 启动 ----------
PIDS=()
cleanup() {
  echo
  say "停止前后端"
  for pid in ${PIDS[@]+"${PIDS[@]}"}; do kill "${pid}" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

say "启动后端 http://127.0.0.1:${API_PORT}（接口文档 /docs）"
(cd "${ROOT}/backend" && ENROLLMENT_STRATEGY="${ENROLLMENT_STRATEGY:-V3}" \
  exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port ${API_PORT}) &
PIDS+=($!)
for _ in $(seq 1 40); do curl -sf "http://127.0.0.1:${API_PORT}/api/v1/dev/ping" >/dev/null && break; sleep 0.5; done
curl -sf "http://127.0.0.1:${API_PORT}/api/v1/dev/ping" >/dev/null || fail "后端没起来，看上面的报错"

say "启动前端 http://127.0.0.1:${WEB_PORT}"
(cd "${ROOT}/frontend" && exec npm run dev -- --port ${WEB_PORT}) &
PIDS+=($!)
for _ in $(seq 1 40); do curl -sf "http://127.0.0.1:${WEB_PORT}" >/dev/null && break; sleep 0.5; done

cat <<EOF

  ✅ 已启动  →  http://127.0.0.1:${WEB_PORT}
     学生账号  S0001 ~ S2000   密码 Passw0rd!
     管理员    admin           密码 Passw0rd!
     后端文档  http://127.0.0.1:${API_PORT}/docs
     当前策略  ${ENROLLMENT_STRATEGY:-V3}（切换：curl -X POST http://127.0.0.1:${API_PORT}/api/v1/dev/strategy/V1）

  按 Ctrl+C 停止。
EOF
command -v open >/dev/null && open "http://127.0.0.1:${WEB_PORT}" || true
wait
