"""运行方式见仓库 CLAUDE.md 的界面流程测试。"""
import os
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import sync_playwright
from vrt_cdl_workflow import verify_cdl_workflow
from scene_parameter_workflow import verify_scene_parameters

ROOT = Path(__file__).resolve().parents[2]
GUI = ROOT / "gui"
API = ROOT / "api-service"


def local_service(stack, directory, name, env, command, cwd, health, *, port=None):
    if port is None:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    log = directory / (name + ".log")
    output = stack.enter_context(log.open("wb"))
    process = subprocess.Popen([*command, str(port)], env=env, cwd=cwd, stdout=output, stderr=output)

    def stop():
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    stack.callback(stop)
    deadline = time.monotonic() + 90
    while process.poll() is None and time.monotonic() < deadline:
        try:
            with urlopen(url + health, timeout=1) as response:
                if response.status == 200 and process.poll() is None:
                    return url
        except (OSError, URLError):
            time.sleep(0.2)
    raise RuntimeError(f"{name} 未就绪。\n{log.read_text(errors='replace')[-3000:]}")


def main():
    python = os.environ.get("API_PYTHON", str(API / ".venv/bin/python"))
    if not os.environ.get("CHANNEL_ENGINE_PATH"):
        raise SystemExit("请设置 CHANNEL_ENGINE_PATH 指向已安装的 ChannelEngine。")
    with TemporaryDirectory(prefix="vrt-cdl-") as tmp, ExitStack() as stack:
        directory = Path(tmp).resolve()
        env = {**os.environ, "USE_MOCK_INSTRUMENTS":"true", "AUTH_MODE":"disabled",
               "BOOTSTRAP_ON_STARTUP":"true", "DATABASE_URL":"sqlite:///" + str(directory / "lab.sqlite"),
               "LOG_DIR":str(directory / "logs"), "META3D_CHANNEL_DATA_DIR":str(directory / "channels")}
        # 引擎按自身安装目录保存日志，临时部署这份服务以隔离日常实验室日志。
        engine_root = directory / "channel-engine-service"
        shutil.copytree(ROOT / "channel-engine-service/app", engine_root / "app",
                        ignore=shutil.ignore_patterns("__pycache__"))
        engine = local_service(stack, directory, "信道引擎", env,
            [python, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port"],
            engine_root, "/api/v1/health")
        api = local_service(stack, directory, "模拟实验室", {**env, "PYTHONPATH":str(API), "CHANNEL_ENGINE_URL":engine},
            [python, str(GUI / "test/cdl_browser_lab.py"), tmp], directory, "/api/openapi.json")
        url = local_service(stack, directory, "测试界面", {**env, "PC06A1_API_TARGET":api, "VRT_VITE_CACHE":str(directory / "vite-cache")},
            [str(GUI / "node_modules/.bin/vite"), "--config", "test/pc06a1Vite.config.mjs", "--configLoader", "runner", "--port"],
            GUI, "/")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel=os.environ.get("CHROMIUM_CHANNEL", "chrome"))
            try:
                verify_scene_parameters(browser.new_page(), url)
                verify_cdl_workflow(browser.new_page(), url)
            finally:
                browser.close()
    print("通过：从场景测试库进入，修正接线、补校准、换场景复用、多条选择、模拟启动并下载归档。")


if __name__ == "__main__":
    main()
