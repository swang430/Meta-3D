"""从正常界面建立新项目，并将上一版本实际保存的模拟项目带入当前版本。"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
from contextlib import ExitStack, closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from environment import ROOT, services
from evidence import Evidence
from playwright.sync_api import sync_playwright
from scope_check import cdl_scope, create_standard, wiring_change
from vrt_replay import history, twin
from tasks import (
    build_project,
    calibration,
    copied_case,
    draft,
    execute_case,
    make_case,
    old_report,
    project_test,
    replacement,
    report_calibration,
    sources,
    wrong_adapter,
)


def version(root):
    return subprocess.check_output(
        ["git", "-C", root, "rev-parse", "HEAD"], text=True
    ).strip()


def checkout(folder, ref, name):
    commit = subprocess.check_output(
        ["git", "-C", ROOT, "rev-parse", "--verify", ref + "^{commit}"], text=True
    ).strip()
    archive = folder / "previous.tar"
    subprocess.run(
        [
            "git",
            "-C",
            ROOT,
            "archive",
            "-o",
            archive,
            commit,
            "api-service",
            "gui",
            "channel-engine-service",
            "api",
            "scripts",
        ],
        check=True,
    )
    dest = folder / name
    with tarfile.open(archive) as f:
        f.extractall(dest, filter="data")
    archive.unlink()
    (dest / "gui/node_modules").symlink_to(
        (ROOT / "gui/node_modules").resolve(), target_is_directory=True
    )
    return dest, commit


def snapshot(db):
    # 仅在浏览器完成操作后核对旧数据是否改变，单独以只读方式打开。
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as con:
        return {
            table: {
                str(r[0]): hashlib.sha256(repr(r).encode()).hexdigest()
                for r in con.execute("SELECT * FROM " + table)
            }
            for table in ("test_executions", "test_reports")
        }


def run(args):
    if not __debug__:
        raise SystemExit("回归依赖断言核对环境和结果；请关闭 Python 优化选项再运行。")
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    errors = []
    for cohort in args.suites:
        run_cohort(args, root, cohort, errors)
    return int(bool(errors))


def run_cohort(args, root, cohort, errors):
    # 现有夹具严格要求 /tmp 路径及全新数据库。
    directory = Path("/tmp") / ("pc06a2-entry-" + uuid4().hex)
    directory.mkdir(mode=0o700)
    try:
        current, current_head = checkout(directory, "HEAD", "current-install")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                channel="chrome",
                headless=not args.headed,
                args=[
                    "--disable-background-networking",
                    "--disable-component-update",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
                ],
            )

            def phase(source, label, initialize, checks, port=None):
                results = Evidence(
                    root / label, args.mpdb.resolve(), args.design.resolve()
                )
                results.database = directory / "browser.sqlite"
                with ExitStack() as stack:
                    url, drivers = services(
                        stack,
                        directory,
                        source,
                        results.design,
                        initialize=initialize,
                        gui_port=port,
                        station="cmw" if cohort in ("lte", "legacy") else cohort,
                    )
                    results.save(
                        "environment",
                        {
                            "build": current_head if source == current else prev,
                            "channel_engine": version(
                                Path(os.environ["CHANNEL_ENGINE_PATH"])
                            ),
                            "browser": browser.version,
                            "database": "一次性 SQLite",
                            "drivers": drivers,
                            "run": directory.name,
                            "network": "仅本机回环",
                        },
                    )
                    for key, func, params in checks:
                        storage = (
                            directory / "browser-state.json"
                            if key.startswith("draft")
                            else None
                        )
                        row = results.check(
                            browser, url, key, func, *params, storage=storage
                        )
                        if row["status"] != "通过":
                            errors.append((label, key))
                        elif (
                            func is execute_case
                            and results.check_notice(key, params[0], historical=label == "previous" and prev.startswith("61172519"))["status"] != "通过"
                        ):
                            errors.append((label, key + "-notice"))
                    return urlsplit(url).port

            twins = [("twin-" + action, twin, (action,)) for action in ("watch", "stop", "leave")]
            if cohort == "twin":
                phase(current, cohort, True, twins)
            elif cohort in ("current", "projects"):
                phase(
                    current,
                    cohort,
                    True,
                    ([] if cohort == "projects" else [
                        ("draft-create", draft, ("create",)),
                        ("draft-resume", draft, ("resume",)),
                        ("case-nr", make_case, ("5G NR", "界面 5G NR")),
                        ("execute-nr", execute_case, ("界面 5G NR",)),
                        ("case-lte", make_case, ("LTE", "界面 LTE")),
                        ("wrong-adapter", wrong_adapter, ("界面 LTE",)),
                        ("cal-low", calibration, (1842, "fixed-h")),
                        ("cal-high", calibration, (3500, "fixed-v")),
                        ("source-selection", sources, ()),
                        ("replacement", replacement, ()),
                    ]) + [
                        ("build-conducted", build_project, ("conducted",)),
                        ("rt-conducted", project_test, ("conducted",)),
                        ("report-calibration", report_calibration, ()),
                        ("build-ota", build_project, ("ota",)),
                        ("rt-ota", project_test, ("ota",)),
                        ("history-conducted", history, ("conducted",)),
                        ("history-ota", history, ("ota",)),
                    ] + (twins if cohort == "current" else []),
                )
            elif cohort == "calibration":
                phase(
                    current,
                    "calibration",
                    True,
                    [
                        ("draft-create", draft, ("create",)),
                        ("draft-resume", draft, ("resume",)),
                        ("cal-low", calibration, (1842, "fixed-h")),
                        ("cal-high", calibration, (3500, "fixed-v")),
                        ("source-selection", sources, ()),
                        ("replacement", replacement, ()),
                    ],
                )
            elif cohort == "cdl":
                phase(
                    current,
                    "cdl",
                    True,
                    [
                        ("cdl-create", create_standard, ()),
                        ("scope-high", cdl_scope, (3500,)),
                        ("scope-low", cdl_scope, (1842,)),
                        ("wiring-change", wiring_change, ()),
                    ],
                )
            elif cohort == "lte":
                phase(
                    current,
                    "lte",
                    True,
                    [
                        ("case-lte", make_case, ("LTE", "界面 LTE")),
                        ("execute-lte", execute_case, ("界面 LTE",)),
                    ],
                )
            else:
                previous, prev = checkout(directory, args.previous, "previous-install")
                port = phase(
                    previous,
                    "previous",
                    True,
                    [
                        ("draft-create", draft, ("create",)),
                        ("case-lte", make_case, ("LTE", "上一版 LTE")),
                        ("old-case-execute", execute_case, ("上一版 LTE",)),
                        ("build-conducted", build_project, ("conducted",)),
                        ("rt-conducted", project_test, ("conducted",)),
                    ],
                )
                before = snapshot(directory / "browser.sqlite")
                phase(
                    current,
                    "upgraded",
                    False,
                    [
                        ("draft-resume", draft, ("resume",)),
                        ("copy-case", copied_case, ()),
                        ("rerun", execute_case, ("从上一版复制的用例",)),
                        ("old-report", old_report, ()),
                    ],
                    port,
                )
                after = snapshot(directory / "browser.sqlite")
                preserved = all(
                    before[t]
                    and all(after[t].get(i) == v for i, v in before[t].items())
                    for t in before
                )
                (root / "upgraded/retention.json").write_text(
                    json.dumps(
                        {
                            "before": before,
                            "after": after,
                            "all_preserved": preserved,
                        },
                        indent=2,
                    )
                )
                if not preserved:
                    errors.append(("upgraded", "retention"))
            # 每个浏览器上下文均已关闭，由 Playwright 外层退出时统一回收浏览器和驱动。
    finally:
        shutil.rmtree(directory)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mpdb", required=True, type=Path)
    p.add_argument("--design", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--previous", default="61172519")
    p.add_argument("--headed", action="store_true", help="在屏幕上显示独立 Chrome 测试窗口")
    p.add_argument(
        "--suites",
        nargs="+",
        choices=("current", "projects", "lte", "legacy", "cdl", "calibration", "twin"),
        default=["current", "lte", "legacy", "cdl"],
    )
    raise SystemExit(run(p.parse_args()))
