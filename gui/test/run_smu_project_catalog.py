"""从真实 4×2 MPDB 查已有设备文件，并从独立设备文件查看来源。使用隔离的模拟登记。"""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright
from run_vrt_cdl import API, GUI, local_service
from vrt_cdl_workflow import select


def serve(root, port):
    db_path = root/"lab.sqlite"
    if db_path.exists() or os.environ["DATABASE_URL"] != "sqlite:///"+str(db_path) or os.environ["USE_MOCK_INSTRUMENTS"] != "true":
        raise ValueError("设备目录回归只允许使用全新模拟数据库")
    import uvicorn
    from app.db.database import init_db, SessionLocal
    from app.main import app
    from app.models.channel_asset import ChannelAsset
    from app.models.lab_profile import LabProfile
    from tests.test_smu_project_inventory import _OLD_SCD
    scene = json.loads(next((root/"channels"/"road-scenes").glob("*/*/scene.json")).read_text())
    init_db()
    with SessionLocal() as db:
        for name,source in [("回归来源已登记",scene["version"]),("回归独立设备文件",None)]:
            # 测试目录条目只演练查找。模拟文件绝不下发到设备。
            digest = sha256(name.encode()).hexdigest()
            path = name+".smu"
            asset = ChannelAsset(name=name,source_type="vendor_file",allowed_targets=[],associated_file_path=path,
                center_frequency_hz=2565000000, payload={"scd_config":dict(_OLD_SCD,arfcn=513000,band="N41",mimo="4x2"),
                    "smu_project_truth":dict(schema_version=1,primary_group=0,size_bytes=len(name.encode()),
                    sha256=digest,instrument_path=path,center_frequencies_hz={"0":2565000000})})
            db.add(asset);db.flush()
            db.add(LabProfile(name=name+"实验室",extra_metadata={"vrt_conducted":[dict(asset_id=str(asset.id),
                sha256=digest,direction="downlink",road_project_version=source)]}))
        db.commit()
    uvicorn.run(app,host="127.0.0.1",port=port)


def exercise(page,url,scene,mpdb_zip):
    page.goto(url)
    page.get_by_role("tab",name="信道工作台").click()
    page.locator("label").get_by_text("RT 动态",exact=True).click()
    panel = page.get_by_role("heading",name="从 MPDB 创建信道工程").locator("xpath=../..")
    with page.expect_response(lambda r:r.url.endswith("/mpdb-projects/import"),timeout=90000) as imported:
        panel.locator("input[type=file]").first.set_input_files(mpdb_zip)
    assert imported.value.json()["source_sha256"] == scene["source_sha256"]
    expect(panel.get_by_text("回归来源已登记 · 传导 · 回归来源已登记实验室",exact=False)).to_be_visible()
    page.get_by_role("tab",name="信道工作台").click()

    page.get_by_role("tab",name="测试管理",exact=True).click()
    page.get_by_role("tab",name="虚拟路测").click()
    page.get_by_role("button",name="选择测试信道",exact=True).click()
    select(page,page,"测试信道",re.compile(scene["project_id"][:8]))
    expect(page.get_by_text("这份 MPDB 已关联的设备工程",exact=True)).to_be_visible()
    expect(page.get_by_text("回归来源已登记 · 传导 · 回归来源已登记实验室",exact=False)).to_be_visible()
    page.get_by_role("button",name="查看此设备文件",exact=True).click()
    expect(page.get_by_role("textbox",name="测试信道",exact=True)).to_have_value("回归来源已登记")
    page.get_by_role("button",name="查看来源工程",exact=True).click()
    expect(page.get_by_role("textbox",name="测试信道",exact=True)).to_have_value(re.compile(scene["project_id"][:8]))
    select(page,page,"测试信道","回归独立设备文件")
    expect(page.get_by_text("来源待核对",exact=True)).to_be_visible()
    expect(page.get_by_role("button",name="查看来源工程",exact=True)).to_have_count(0)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("mpdb_zip",type=Path)
    parser.add_argument("saved_scene",type=Path)
    args=parser.parse_args()
    scene=json.loads((args.saved_scene/"scene.json").read_text())
    with ZipFile(args.mpdb_zip) as archive:
        assert sha256(archive.read("R0B0S0D.mpdb")).hexdigest()==scene["source_sha256"]
    assert (len(scene["tx_ports"]),len(scene["rx_ports"]),scene["source_frames"])==(4,2,38)
    with TemporaryDirectory(prefix="vrt-device-catalog-") as tmp, ExitStack() as stack:
        root=Path(tmp).resolve()
        dest=root/"channels"/"road-scenes"/scene["source_sha256"]/scene["version"]
        dest.mkdir(parents=True)
        for name in ("scene.json","project.zip"):
            shutil.copyfile(args.saved_scene/name,dest/name)
        env={**os.environ,"USE_MOCK_INSTRUMENTS":"true","BOOTSTRAP_ON_STARTUP":"true",
             "DATABASE_URL":"sqlite:///"+str(root/"lab.sqlite"),"META3D_CHANNEL_DATA_DIR":str(root/"channels"),
             "LOG_DIR":str(root/"logs"),"PYTHONPATH":str(API)+os.pathsep+os.environ.get("PYTHONPATH","")}
        api=local_service(stack,root,"模拟实验室",env,[str(API/".venv/bin/python"),str(Path(__file__).resolve()),"serve",tmp],API,"/api/openapi.json")
        url=local_service(stack,root,"测试界面",{**env,"PC06A1_API_TARGET":api,"VRT_VITE_CACHE":str(root/"vite")},
              [str(GUI/"node_modules/.bin/vite"),"--config","test/pc06a1Vite.config.mjs","--configLoader","runner","--port"],GUI,"/")
        with sync_playwright() as runner:
            browser=runner.chromium.launch(channel="chrome")
            try:
                exercise(browser.new_page(),url,scene,args.mpdb_zip)
            finally:
                browser.close()
    print("已核对真实四发两收来源，由 MPDB 查看设备登记，从设备文件返回同一波形版本，独立文件保留来源待核对。")


if __name__=="__main__":
    if sys.argv[1]=="serve":
        serve(Path(sys.argv[2]).resolve(),int(sys.argv[3]))
    else:
        main()
