"""启动本机持久化模拟培训环境。停止时只回收本次启动的进程。"""
from contextlib import closing
import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import urlopen

from dotenv import dotenv_values
import psycopg2
from sqlalchemy.engine import URL, make_url

ROOT = Path(__file__).resolve().parents[1]
API = ROOT / "api-service"
CE = ROOT / "channel-engine-service"
STATE = Path.home() / "Library/Application Support/Meta-3D/training"
DB = "meta3d_mock"
ROLE = "meta3d_trainer"
GUI_URL = "http://127.0.0.1:5174"
# 仅可连接本地培训服务和 Docker PostgreSQL；排除日常服务和局域网仪表。
PROFILE = ('(version 1)(allow default)(deny network-outbound)'
           + ''.join(f'(allow network-outbound (remote ip "localhost:{port}"))'
                     for port in (5174, 8100, 8101, 5432)))


def verified_training_login(url):
    try:
        with closing(psycopg2.connect(host=url.host, port=url.port, dbname=DB, user=ROLE,
                                     password=url.password, connect_timeout=3)) as con, con.cursor() as cur:
            cur.execute("""SELECT current_database(), current_user, pg_get_userbyid(datdba),
                                  rolsuper OR rolcreatedb OR rolcreaterole
                           FROM pg_database, pg_roles
                           WHERE datname=current_database() AND rolname=current_user""")
            if cur.fetchone() != (DB, ROLE, ROLE, False):
                sys.exit("数据库身份与培训配置不符，已停止启动。")
            return True
    except psycopg2.OperationalError:
        return False


def database_url():
    keyfile = STATE / "database.key"
    if not keyfile.exists():
        password = secrets.token_urlsafe(32)
        with keyfile.open("x") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(password)
    password = keyfile.read_text().strip()
    url = URL.create("postgresql+psycopg2", username=ROLE, password=password,
                     host="127.0.0.1", port=5432, database=DB)
    if verified_training_login(url):
        return url.render_as_string(hide_password=False)
    # 首次建库只连接 postgres 管理库。使用现有本地实例的凭据。
    configured = os.environ.get("DATABASE_URL") or dotenv_values(API / ".env").get("DATABASE_URL")
    if not configured:
        sys.exit("首次启动需要本地 PostgreSQL 的连接配置，请检查 api-service/.env。")
    admin = make_url(configured)
    if admin.get_backend_name() != "postgresql" or admin.host not in {"127.0.0.1","localhost"} or admin.port not in (None,5432):
        sys.exit("培训入口仅支持本机 5432 端口的 PostgreSQL。")
    with closing(psycopg2.connect(host="127.0.0.1", port=5432, user=admin.username,
                                 password=admin.password, dbname="postgres", connect_timeout=5)) as con:
        con.autocommit = True
        with con.cursor() as cur:
            cur.execute("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=%s", (DB,))
            owner = cur.fetchone()
            if owner and owner[0] != ROLE:
                sys.exit("已有同名数据库的所有者不是培训账号。请核对；已有库未被修改。")
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (ROLE,))
            if not cur.fetchone():
                cur.execute("CREATE ROLE meta3d_trainer LOGIN PASSWORD %s", (password,))
            if not owner:
                cur.execute("CREATE DATABASE meta3d_mock OWNER meta3d_trainer")
    # 用培训账号验证实际库和所有者，再允许执行迁移。登录失败不要循环创建账号。
    if not verified_training_login(url):
        sys.exit("培训账号无法登录。请检查本机数据库和保留的 database.key，已有记录未被重置。")
    return url.render_as_string(hide_password=False)


def start(open_browser):
    sandbox = Path("/usr/bin/sandbox-exec")
    if not sandbox.is_file():
        sys.exit("此培训启动器需要 macOS 本机网络隔离。")
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (STATE / "running.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        if open_browser:
            try:
                with urlopen(GUI_URL + "/api/v1/instruments/hal/status", timeout=3) as response:
                    if json.load(response).get("mode") == "mock_force":
                        subprocess.run(["/usr/bin/open", GUI_URL], check=True)
                        return
            except (URLError, TimeoutError):
                pass
        sys.exit(f"培训服务已在启动或运行，请打开 {GUI_URL}")
    for port in (5174, 8100, 8101):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                sys.exit(f"培训端口 {port} 正被其他进程使用，请核对后重试。")
    engine = os.environ.get("CHANNEL_ENGINE_PATH") or dotenv_values(CE / ".env").get("CHANNEL_ENGINE_PATH")
    if not engine or not Path(engine).is_dir():
        sys.exit("请在 channel-engine-service/.env 配置已有的 CHANNEL_ENGINE_PATH。")
    tmp = STATE / "tmp"
    tmp.mkdir(exist_ok=True)
    base = {k: os.environ[k] for k in ("HOME","PATH","LANG","USER") if k in os.environ}
    base.update(TRAINING_WORKSPACE="true", TMPDIR=str(tmp), CHANNEL_ENGINE_PATH=engine)
    api_env = dict(base, PYTHONPATH=str(API), USE_MOCK_INSTRUMENTS="true", META3D_SEED_DEMO_LAB="true",
                   DATABASE_URL=database_url(), CHANNEL_ENGINE_URL="http://127.0.0.1:8101",
                   META3D_CHANNEL_DATA_DIR=str(STATE / "channels"), META3D_HARDWARE_ARTIFACTS_DIR=str(STATE / "hardware_artifacts"),
                   LOG_DIR=str(STATE / "logs"))
    isolated = [str(sandbox), "-p", PROFILE]
    subprocess.run([*isolated, sys.executable, "-m", "alembic", "-c", str(API/"alembic.ini"),
                    "upgrade", "head"], cwd=STATE, env=api_env, check=True)
    children = []

    def launch(cmd, env, cwd, health):
        proc = subprocess.Popen([*isolated, *cmd], cwd=cwd, env=env, start_new_session=True)
        children.append(proc)
        for _ in range(180):
            if proc.poll() is not None:
                raise RuntimeError(f"培训服务启动失败：{health}")
            try:
                with urlopen(health, timeout=2) as response:
                    if health.endswith("/api/v1/health") and ":8100/" in health:
                        status = json.load(response)
                        if not (status["database_connected"] and status["mock_instruments"] and status["channel_engine_available"]):
                            raise RuntimeError("培训后端没有连接到预期的数据库或信道服务。")
                    return
            except (URLError, TimeoutError):
                time.sleep(0.5)
        raise RuntimeError(f"等待培训服务超时：{health}")

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        launch([str(CE/".venv/bin/python"), "-m", "uvicorn", "app.main:app", "--port", "8101"],
               dict(base, PYTHONPATH=str(CE), LOG_DIR=str(STATE / "logs")), STATE, "http://127.0.0.1:8101/api/v1/health")
        launch([sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8100"],
               api_env, STATE, "http://127.0.0.1:8100/api/v1/health")
        with urlopen("http://127.0.0.1:8100/api/v1/instruments/hal/status", timeout=5) as response:
            if json.load(response)["mode"] != "mock_force":
                raise RuntimeError("培训启动失败：仪表服务没有使用强制模拟模式。")
        launch([str(ROOT/"gui/node_modules/.bin/vite"), "--host", "127.0.0.1", "--port", "5174", "--strictPort"],
               dict(base, VITE_CALIBRATION_MOCK_MODE="disabled", TRAINING_DATA_DIR=str(STATE)), ROOT/"gui", GUI_URL)
        print(f"模拟培训已启动：{GUI_URL}　数据库 {DB}。Ctrl+C 关闭培训，数据保留。", flush=True)
        if open_browser:
            subprocess.run(["/usr/bin/open", GUI_URL], check=True)
        while all(p.poll() is None for p in children):
            time.sleep(1)
        raise RuntimeError("培训服务已退出，请查看上方日志。")
    except KeyboardInterrupt:
        pass
    finally:
        for p in reversed(children):
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGTERM)
        for p in children:
            try:
                p.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--open", action="store_true", help="启动后打开培训页面")
    start(parser.parse_args().open)
