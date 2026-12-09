"""从系统校准和射频拓扑进入同一任务，只连接临时数据库和模拟仪器。"""
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from vna_sweep_workflow import verify_sweeps, verify_direct_capture
from calibration_replacement_workflow import seed_replacement_graph, verify_replacement
from emquest_import_workflow import verify_emquest_import
from external_source_workflow import verify_external_source_calibration
from run_vrt_cdl import API, GUI, local_service


def verify(page, url):
    page.goto(url)
    lab = page.get_by_role("textbox", name="当前 LabProfile", exact=True)
    def select(control, text):
        control.click()
        page.get_by_role("option").filter(has_text=text).click()
    select(lab, "PC06A2入口甲")
    system = page.get_by_role("tab", name="系统校准", exact=True)
    system.click()
    page.get_by_role("button", name="首次校准系统").click()
    graph = page.get_by_role("textbox", name="本次采用的接线图")
    # 在操作员读完图库、尚未选择接线图时，另一客户端保存了新版接线。
    expect(graph).to_be_enabled()
    labs = page.request.get(url + "/api/v1/lab-profiles").json()
    lab_id = next(item["id"] for item in labs if item["name"] == "PC06A2入口甲")
    path = url + "/api/v1/switch-topologies"
    saved = next(g for g in page.request.get(path, params={"lab_profile_id": lab_id}).json()["items"]
                 if g["name"]=="PC06A2入口显式路径甲")
    changed = page.request.patch(path + "/" + saved["id"], params={"lab_profile_id": lab_id},
                                 data={"expected_revision": saved["revision"], "name": saved["name"] + "新版"})
    assert changed.ok, changed.text()
    select(graph, "显式路径甲")
    expect(page.get_by_text("通路范围待核对", exact=False)).to_be_visible()
    expect(page.get_by_text("在已保存的接线图中匹配到", exact=False)).to_have_count(0)
    page.get_by_role("button", name="重新读取接线与通路").click()
    page.get_by_role("button", name="按当前接线重新核对").click()
    page.get_by_text("在已保存的接线图中匹配到 2 条通路。").wait_for()
    page.get_by_role("button", name="打开接线、采集与采用").click()
    page.get_by_test_id("route-calibration-panel").wait_for()
    page.get_by_role("button", name="更换部件后复校").click()
    select(graph, "显式路径甲")
    select(page.get_by_role("textbox", name="更换的部件或接线"), "fixed-v")
    match = page.get_by_text("在已保存的接线图中匹配到 1 条通路。")
    match.wait_for()
    page.reload()
    system.click()
    page.get_by_role("button", name="继续上次校准").click()
    match.wait_for()
    expect(page.get_by_role("textbox", name="更换的部件或接线")).to_have_value(re.compile(".*fixed-v.*"))
    page.get_by_role("button", name="进入当前实验室射频拓扑").click()
    page.get_by_role("button", name="按此接线图准备校准").click()
    page.get_by_role("heading", name="首次校准范围").wait_for()
    page.get_by_text("在已保存的接线图中匹配到 2 条通路。").wait_for()


def main():
    python = str(API / ".venv/bin/python")
    with ExitStack() as stack:
        directory = Path("/tmp") / ("pc06a2-entry-" + uuid4().hex)
        directory.mkdir()
        stack.callback(shutil.rmtree, directory)
        tmp = str(directory)
        env = {**os.environ, "DATABASE_URL": "sqlite:///" + tmp + "/browser.sqlite",
               "PYTHONPATH": str(API), "USE_MOCK_INSTRUMENTS": "true", "AUTH_MODE": "disabled",
               "BOOTSTRAP_ON_STARTUP": "true", "LOG_DIR": str(directory / "logs")}
        subprocess.run([python, str(API / "tests/pc06a2_entry_browser_fixture.py")], cwd=directory, env=env, check=True)
        # 乙实验室专用于离线导入：移除它自己的全部仪器绑定，甲维持原入口回归。
        with sqlite3.connect(directory / "browser.sqlite") as db:
            changed = db.execute("UPDATE lab_profiles SET instrument_bindings = '[]' WHERE name = ?", ("PC06A2入口乙",))
            assert changed.rowcount == 1
            seed_replacement_graph(db)
        api = local_service(stack, directory, "api", env, [python, "-m", "uvicorn", "app.main:app", "--port"], directory, "/api/openapi.json")
        url = local_service(stack, directory, "gui", {**env, "PC06A1_API_TARGET": api, "VRT_VITE_CACHE": str(directory / "vite-cache")},
                            [str(GUI / "node_modules/.bin/vite"), "--config", "test/pc06a1Vite.config.mjs", "--configLoader", "runner", "--port"], GUI, "/")
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome")
            try:
                page = browser.new_page()
                verify(page, url)
                verify_sweeps(page, directory / "browser.sqlite")
                verify_replacement(page)
                verify_direct_capture(page)
                verify_emquest_import(page, url)
                verify_external_source_calibration(page, url)
            except Exception:
                print(page.locator("body").inner_text()[-8000:])
                raise
            finally:
                browser.close()
    print("通过：首次校准、局部复校、刷新继续、从射频拓扑带入接线，以及无仪器绑定实验室的导入、逐频回读、原件下载和新旧曲线比较；专用线、共用馈线、参考线及未知映射的范围预览和换件登记；从换件复校直接采集、拒绝模式错配、取消、逐频查看和原件下载。")


if __name__ == "__main__":
    main()
