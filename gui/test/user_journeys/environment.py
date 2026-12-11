"""macOS 隔离服务。操作系统只允许服务及其子进程向本机回环地址发起连接。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

TEST = Path(__file__).resolve().parent
sys.path.insert(0, str(TEST.parent))
from run_vrt_cdl import local_service

ROOT = TEST.parents[2]
LOOPBACK = '(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote ip "localhost:*"))'


def services(
    stack, directory, source, design, *, initialize, gui_port=None, station="uxm"
):
    api, gui = source / "api-service", source / "gui"
    python = sys.executable
    sandbox = ["/usr/bin/sandbox-exec", "-p", LOOPBACK]
    database = directory / "browser.sqlite"
    base = {
        k: os.environ[k]
        for k in ("PATH", "HOME", "LANG", "CHANNEL_ENGINE_PATH")
        if k in os.environ
    }
    env = dict(
        base,
        USE_MOCK_INSTRUMENTS="true",
        BOOTSTRAP_ON_STARTUP="true",
        AUTH_MODE="disabled",
        DATABASE_URL="sqlite:///" + str(database),
        LOG_DIR=str(directory / "logs"),
        TMPDIR=str(directory),
        META3D_CHANNEL_DATA_DIR=str(directory / "channels"),
        PYTHONPATH=str(api),
    )
    if initialize:
        assert not database.exists()
        subprocess.run(
            [*sandbox, python, str(api / "tests/pc06a2_entry_browser_fixture.py")],
            cwd=directory,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            [*sandbox, python, str(TEST / "fixture.py"), "setup", str(design), station],
            cwd=directory,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    engine_dir = directory / "ce"
    shutil.copytree(
        source / "channel-engine-service/app", engine_dir / "app", dirs_exist_ok=True
    )
    ce_env = {**env, "PYTHONPATH": str(engine_dir)}
    engine = local_service(
        stack,
        directory,
        "engine",
        ce_env,
        [*sandbox, python, "-m", "uvicorn", "app.main:app", "--port"],
        engine_dir,
        "/api/v1/health",
    )
    api_url = local_service(
        stack,
        directory,
        "api",
        {**env, "CHANNEL_ENGINE_URL": engine},
        [*sandbox, python, str(TEST / "fixture.py"), "serve"],
        directory,
        "/api/openapi.json",
    )
    drivers = json.loads((directory / "drivers.json").read_text())
    assert "baseStation" in drivers and "channelEmulator" in drivers
    url = local_service(
        stack,
        directory,
        "gui",
        {
            **env,
            "PC06A1_API_TARGET": api_url,
            "VRT_VITE_CACHE": str(directory / "vite"),
        },
        [
            *sandbox,
            str(gui / "node_modules/.bin/vite"),
            "--config",
            "test/pc06a1Vite.config.mjs",
            "--configLoader",
            "runner",
            "--port",
        ],
        gui,
        "/",
        port=gui_port,
    )
    return url, drivers
