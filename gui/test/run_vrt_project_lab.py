"""以两个已保存的四发两收工程目录回归。仅访问新建的模拟数据库。"""
import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import shutil
from zipfile import ZipFile
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader
from run_vrt_cdl import API, GUI, local_service
from vrt_cdl_workflow import select


def exercise(page, url, scenes, links):
    page.goto(url)
    page.get_by_role("tab", name="测试管理", exact=True).click()
    page.get_by_role("tab", name="虚拟路测").click()
    page.get_by_role("button", name="选择测试信道", exact=True).click()
    def choose(project, scenario):
        if project["project_id"][:8] not in page.get_by_role("textbox", name="测试信道", exact=True).input_value():
            select(page, page, "测试信道", re.compile(project["project_id"][:8]))
        select(page, page, "本次测试场景", re.compile(scenario))
        select(page, page, "实验室", "传导接线复用验收")
    choose(scenes[0], "Highway High Speed")
    expect(page.get_by_text("本实验室尚无已登记", exact=False)).to_be_visible()
    page.get_by_role("tab", name="实验室配置", exact=True).click()
    select(page, page, "当前 LabProfile", re.compile("传导接线复用验收"))
    page.get_by_role("tab", name="射频拓扑", exact=True).click()
    page.locator("label").get_by_text("传导直连接线", exact=True).click()
    def adopt(name):
        select(page, page, "传导射频拓扑", re.compile(name))
        page.get_by_role("button", name="保存为本实验室当前接线").click()
    adopt("缺两个发射口")
    expect(page.get_by_role("alert").filter(has_text="基站发射口 3、4")).to_be_visible()
    for name in ("完整接线甲", "完整接线乙"):
        adopt(name)
        expect(page.get_by_role("textbox", name="同端口更换的电缆")).to_be_visible()
    select(page, page, "同端口更换的电缆", re.compile("Test UE 2$"))
    page.get_by_label("新电缆标识").fill("RX2-替换线")
    page.get_by_role("button", name="登记换线并查看复校范围").click()
    paths = "1→2、2→2、3→2、4→2"
    expect(page.get_by_text(re.compile("RX2-替换线.*"+paths))).to_be_visible()
    page.get_by_role("tab", name="测试管理", exact=True).click()
    page.get_by_role("tab", name="虚拟路测").click()
    if not page.get_by_role("textbox",name="测试信道",exact=True).is_visible():
        page.get_by_role("button", name="选择测试信道", exact=True).click()
    choose(scenes[1], "Urban Canyon")
    configure = page.get_by_role("button", name="配置本次传导测试", exact=True)
    expect(configure).to_have_count(1)
    page.locator("label").get_by_text("真机播放", exact=True).click()
    expect(page.get_by_text("尚无可追溯到此版本", exact=False)).to_be_visible()
    expect(configure).to_have_count(0)
    page.locator("label").get_by_text("模拟播放", exact=True).click()
    choose(scenes[1], "Highway High Speed")
    expect(configure).to_have_count(1)
    configure.first.click()
    dialog = page.get_by_role("dialog", name="传导测试准备与执行")
    expect(dialog.get_by_text(re.compile(paths))).to_be_visible()
    dialog.get_by_label("调整本次网络、终端、业务和指标").check()
    # 工程载频取自原包；本次网络采用相符的频段。
    dialog.get_by_label("本次频段").fill("n41")
    dialog.get_by_label("从起点开始模拟播放的秒数",exact=False).fill("1")
    with page.expect_response(lambda r:r.url.endswith("/conducted/executions") and r.request.method=="POST") as response:
        dialog.get_by_role("button", name="保存准备记录").click()
    record=response.value.json()
    snapshot=record["config"]["conducted"]
    assert snapshot["ready"], snapshot["reasons"]
    assert snapshot["binding"]["execution_mode"] == "simulated" and len(snapshot["port_mapping"]) == 8
    assert snapshot["playback"]["package_sha256"] == scenes[1]["package_sha256"]
    assert snapshot["playback"]["source_frames"] == scenes[1]["source_frames"]
    assert {row["file"]:row["sha256"] for row in snapshot["asset"]["links"]} == links
    dialog.get_by_role("button",name="启动传导测试",exact=True).click()
    expect(dialog.get_by_text(re.compile(r"执行编号 .+ · 服务端状态 执行完成"))).to_be_visible(timeout=60000)
    with page.expect_response(lambda r:r.url.endswith("/"+record["execution_id"]+"/report")) as response:
        dialog.get_by_role("button",name="查看报告",exact=True).click()
    report=response.value.json()
    assert report["overall_result"]=="undetermined" and report["pass_rate"] is None
    assert report["conducted_setup"]["port_mapping"] == snapshot["port_mapping"]
    assert report["conducted_setup"]["road_project"] == snapshot["road_project"]
    assert report["observations"] and all(row["provenance"] in ("simulated", "unverified") for row in report["observations"])
    page.keyboard.press("Escape")
    dialog.get_by_role("button",name="归档报告",exact=True).click()
    with page.expect_download() as download:
        dialog.get_by_role("link",name="下载归档报告").click()
    assert "未判定" in PdfReader(download.value.path()).pages[0].extract_text()
    print("通过：两个原包、两个道路场景、缺接线和两套接线、真机缺工程、模拟执行、归档及下载。",record["execution_id"])


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("versions",nargs=2,type=Path)
    args=parser.parse_args()
    with TemporaryDirectory(prefix="vrt-project-lab-") as tmp, ExitStack() as stack:
        root=Path(tmp).resolve()
        scenes=[]
        for folder in args.versions:
            scene=json.loads((folder/"scene.json").read_text())
            dest=root/"channels/road-scenes"/scene["source_sha256"]/scene["version"]
            dest.mkdir(parents=True)
            for filename in ("scene.json","project.zip"):
                shutil.copyfile(folder/filename,dest/filename)
            scenes.append(scene)
        assert scenes[0]["version"] != scenes[1]["version"]
        with ZipFile(args.versions[1]/"project.zip") as archive:
            links = {row["file"]:row["sha256"] for row in json.loads(archive.read("manifest.json"))["links"]}
        assert len(links) == 8
        env={**os.environ,"USE_MOCK_INSTRUMENTS":"true","BOOTSTRAP_ON_STARTUP":"true","DATABASE_URL":"sqlite:///"+str(root/"lab.sqlite"),
             "META3D_CHANNEL_DATA_DIR":str(root/"channels"),"LOG_DIR":str(root/"logs"),"PYTHONPATH":str(API)}
        api=local_service(stack,root,"模拟实验室",env,[os.environ.get("API_PYTHON", str(API / ".venv/bin/python")),str(GUI/"test/vrt_project_lab_fixture.py"),tmp],API,"/api/openapi.json")
        url=local_service(stack,root,"测试界面",{**env,"PC06A1_API_TARGET":api,"VRT_VITE_CACHE":str(root/"vite")},
                          [str(GUI/"node_modules/.bin/vite"),"--config","test/pc06a1Vite.config.mjs","--configLoader","runner","--port"],GUI,"/")
        with sync_playwright() as runner:
            browser=runner.chromium.launch(channel="chrome")
            page=browser.new_page()
            try:
                exercise(page,url,scenes,links)
            except Exception:
                print(page.locator("body").inner_text()[-5000:])
                raise
            finally:
                browser.close()


if __name__=="__main__":
    main()
