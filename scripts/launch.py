"""Windows 选课系统启动与停止入口。"""
import asyncio
import msvcrt
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
import urllib.request
import webbrowser

home = Path(os.environ["LOCALAPPDATA"]) / "CourseEnrollment"
home.mkdir(parents=True, exist_ok=True)
project = Path(__file__).resolve().parents[1]
url = "http://127.0.0.1:5173/"
stop = home / "stop.flag"
started = home / "ready.flag"
pg = [str(home / "native/bin/pg_ctl.exe"), "-D", str(home / "pg")]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ready() -> bool:
    try:
        with opener.open(url, timeout=1) as res:
            if "课序" not in res.read().decode():
                return False
        with opener.open(url + "api/v1/dev/ping", timeout=1) as res:
            return res.status == 200
    except (OSError, UnicodeError):
        return False


def database_url() -> str:
    from dotenv import dotenv_values

    value = dotenv_values(project / "backend/.env").get("DATABASE_URL")
    if not value:
        raise RuntimeError("请先在 backend/.env 中配置 DATABASE_URL")
    return value


def uses_demo_db(db_url: str) -> bool:
    address = urlsplit(db_url)
    return (
        address.hostname == "127.0.0.1"
        and address.port == 55574
        and Path(pg[0]).is_file()
        and (home / "pg/PG_VERSION").is_file()
    )


async def check_db(db_url: str) -> None:
    import asyncpg

    dsn = db_url.replace("postgresql+asyncpg:", "postgresql:", 1)
    conn = await asyncpg.connect(dsn, timeout=5)
    try:
        await conn.fetchval("SELECT count(*) FROM sections")
    finally:
        await conn.close()


def serve() -> None:
    node = shutil.which("node.exe")
    if not node:
        raise FileNotFoundError("未找到 Node.js")
    db_url = database_url()
    processes = []
    owns_db = False
    try:
        if uses_demo_db(db_url) and subprocess.run(pg + ["status"]).returncode:
            subprocess.run(pg + ["-l", str(home / "postgres.log"), "-o",
                           "-h 127.0.0.1 -p 55574", "-w", "start"], check=True)
            owns_db = True
        asyncio.run(check_db(db_url))
        for cwd, args, env in (
            ("backend", [sys.executable, "-m", "uvicorn", "app.main:app",
             "--host", "127.0.0.1", "--port", "8000"],
             {"ENROLLMENT_STRATEGY": "V3", "DATABASE_URL": db_url}),
            ("frontend", [node, "node_modules/vite/bin/vite.js", "--host",
             "127.0.0.1", "--port", "5173"], {"API_PROXY_TARGET": "http://127.0.0.1:8000"}),
        ):
            processes.append(subprocess.Popen(
                args, cwd=project / cwd, env={**os.environ, **env},
                stdout=sys.stdout, stderr=sys.stderr, creationflags=subprocess.CREATE_NO_WINDOW))
        deadline = time.monotonic() + 90
        while not stop.exists():
            if any(p.poll() is not None for p in processes):
                raise RuntimeError("服务意外退出，请检查端口和日志")
            if not started.exists():
                if ready():
                    started.touch()
                elif time.monotonic() > deadline:
                    raise TimeoutError("启动超时")
            time.sleep(0.4)
    finally:
        started.unlink(missing_ok=True)
        for proc in reversed(processes):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
        if owns_db:
            subprocess.run(pg + ["-m", "fast", "-w", "stop"], check=True)
        stop.unlink(missing_ok=True)


def launch() -> None:
    # 启动窗口和服务分离，关闭窗口后仍可以使用停止入口。
    if started.exists() and ready():
        webbrowser.open(url)
        return
    log_path = home / "app.log"
    with log_path.open("a", encoding="utf-8") as log:
        proc = subprocess.Popen([sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "serve"],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    print("正在启动选课系统，请稍候……", flush=True)
    for _ in range(240):
        if started.exists() and ready():
            print(url)
            webbrowser.open(url)
            return
        if proc.poll() not in (None, 0):
            break
        time.sleep(0.4)
    raise RuntimeError(f"未能启动。请查看 {log_path}")


if __name__ == "__main__":
    if sys.argv[1:] == ["stop"]:
        stop.touch()
        for _ in range(60):
            if not stop.exists():
                break
            time.sleep(0.15)
    elif sys.argv[1:] == ["serve"]:
        # 多次双击共用一套服务。退出时 Windows 自动释放文件锁。
        with (home / "run.lock").open("a+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                sys.exit(0)
            started.unlink(missing_ok=True)
            stop.unlink(missing_ok=True)
            serve()
    else:
        launch()
