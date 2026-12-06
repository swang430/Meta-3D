"""隔离 HTTP + Chrome：从高速道路带入 CMW 历史样本、编辑、重查并冻结准备。永不启动仪器。"""
import os
import re
import sys
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def main():
    from playwright.sync_api import expect, sync_playwright
    from run_vrt_cdl import API, GUI, local_service
    from vrt_cdl_workflow import select

    with TemporaryDirectory(prefix="vrt-b41-scene-") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        env = {**os.environ, "DATABASE_URL":"sqlite:///" + str(root/"lab.sqlite"), "USE_MOCK_INSTRUMENTS":"true",
               "AUTH_MODE":"disabled", "BOOTSTRAP_ON_STARTUP":"true", "LOG_DIR":str(root/"logs"),
               "META3D_CHANNEL_DATA_DIR":str(root/"channels"), "PYTHONPATH":str(API)}
        api = local_service(stack,root,"全模拟临时实验室",env,[os.environ.get("API_PYTHON", str(API/".venv/bin/python")),__file__,tmp],API,"/api/openapi.json")
        url = local_service(stack,root,"场景工作台",{**env,"PC06A1_API_TARGET":api,"VRT_VITE_CACHE":str(root/"vite")},
            [str(GUI/"node_modules/.bin/vite"),"--config","test/pc06a1Vite.config.mjs","--configLoader","runner","--port"],GUI,"/")
        with sync_playwright() as runner:
            browser = runner.chromium.launch(channel="chrome")
            try:
                page = browser.new_page()
                commands = []
                page.on("request",lambda req: commands.append(req.url) if req.method == "POST" and
                        (req.url.endswith("/control") or req.url.endswith("/configure-idle-cell")) else None)
                page.goto(url)
                # 新库内建一份明确的交叉接线；拓扑页和场景必须消费同一个 ID。
                graph = {"name":"离线交叉传导接线","topology_type":"MIMO_2x2",
                    "base_station":{"device_id":"bs","model":"CMW500","tx_ports":2,"max_bandwidth_mhz":20},
                    "channel_emulator":{"device_id":"ce","model":"F64","input_ports":2,"output_ports":2},
                    "dut":{"device_id":"rx","model":"UE","antenna_ports":2},
                    "connections":[dict(connection_id=f"wire-{n}",source_device_id=a,source_port=i,
                        target_device_id=b,target_port=j,cable_type="custom",cable_length_m=None,
                        loss_db=None,compensate_loss=False) for n,(a,i,b,j) in enumerate(
                        [("bs",1,"ce",2),("bs",2,"ce",1),("ce",1,"rx",1),("ce",2,"rx",2)])]}
                response=page.request.post(api+"/api/v1/road-test/topologies",data=graph)
                assert response.ok, response.text()
                topology_id=response.json()["id"]
                page.get_by_text("实验室配置",exact=True).first.click()
                select(page,page,"当前 LabProfile",re.compile("回归传导实验室"))
                page.get_by_role("tab",name="射频拓扑").click()
                page.get_by_text("传导直连接线",exact=True).click()
                with page.expect_response(lambda r:r.url.endswith("/road-test/topologies/"+topology_id)):
                    select(page,page,"传导射频拓扑",re.compile("离线交叉传导接线"))
                expect(page.get_by_role("row").filter(has_text="bs").first.get_by_role("cell")).to_have_text(["bs","1","ce","2"])
                page.get_by_role("button", name="保存为本实验室当前接线").click()
                expect(page.get_by_role("textbox", name="同端口更换的电缆")).to_be_visible()
                page.get_by_text("测试管理",exact=True).first.click(timeout=60000)
                page.get_by_role("tab",name="虚拟路测").click()
                card = page.locator(".mantine-Card-root").filter(has_text="Highway High Speed")
                card.get_by_role("button",name="准备测试",exact=True).click()
                page.get_by_role("button",name="传导测试",exact=True).click()
                select(page,page,"测试信道",re.compile("未登记的正式四发两收工程"))
                page.get_by_text("补登记已有设备工程的端口分配",exact=True).click(timeout=6000)
                expect(page.get_by_role("textbox",name="工程使用的实验室")).to_be_visible()
                select(page,page,"测试信道",re.compile("回归传导模拟清单"))
                page.get_by_role("button",name="用此信道准备测试").click()
                dialog = page.get_by_role("dialog",name="传导测试准备与执行")
                select(page,dialog,"实验室","回归传导实验室")
                expect(dialog.get_by_role("textbox",name="传导射频拓扑")).to_have_value(re.compile("离线交叉传导接线"))
                expect(dialog.get_by_role("textbox",name="传导射频拓扑")).to_be_disabled()
                dialog.get_by_role("button",name="从已跑通的 CMW500 用例带入网络").click()
                select(page,dialog,"来源用例与执行记录",re.compile("原用例"))
                dialog.get_by_role("button",name="采用此网络并测量 CMW 下行吞吐").click()
                freq = dialog.get_by_role("textbox",name="中心频率（MHz）",exact=True)
                expect(freq).to_have_value("2565")
                with page.expect_response(lambda res: res.url.endswith("/conducted/prepare") and
                        (res.request.post_data_json.get("test_settings") or {}).get("center_frequency_mhz")==3500) as rejected:
                    freq.fill("3500")
                reason=next(r for r in rejected.value.json()["reasons"] if "B41" in r and "下行工作点" in r)
                expect(dialog.get_by_text(reason,exact=True)).to_be_visible()
                freq.fill("2565")
                dialog.get_by_label("每个独立吞吐测量窗口的 LTE 子帧数").fill("1000")
                with page.expect_response(lambda res:res.url.endswith("/conducted/executions") and res.request.method=="POST") as receipt:
                    dialog.get_by_role("button",name="保存准备记录").click()
                assert receipt.value.ok,receipt.value.text()
                setup = receipt.value.json()["config"]["conducted"]
                effective = setup["test_settings"]
                assert setup["topology_id"]==topology_id
                assert effective["source_execution_id"] and effective["band"]=="B41"
                assert effective["center_frequency_mhz"]==2565 and effective["lte_window_subframes"]==1000
                assert effective["traffic"]["type"]=="cmw_dl_throughput" and not effective["traffic"].get("data_rate_mbps")
                assert setup["network_source"]["execution_id"]==effective["source_execution_id"]
                assert setup["network_source_changes"]["lte_window_subframes"]=={"original":5000,"effective":1000}
                assert reason not in setup["reasons"]
                assert not setup["ready"] and not commands
                expect(dialog.get_by_role("button",name="启动传导测试")).to_be_disabled()
                print("通过：射频拓扑页读取交叉接线 → 高速道路选择实验室后自动带入其接线 → 导入、改错、保存；数据库快照拓扑编号一致。未发启动或仪器配置请求。")
            finally:
                browser.close()


if __name__=="__main__":
    if len(sys.argv)>1:
        from cdl_browser_lab import main as serve
        from tests.vrt_cmw_history_fixture import seed_source
        from app.db.database import SessionLocal
        from app.main import app
        from app.models.instrument import InstrumentCategory
        from app.services.bootstrap import run_bootstrap_on_startup
        from app.services.instrument_hal_service import get_hal_service, is_mock_driver

        def seed_isolated(db):
            from app.models.channel_asset import ChannelAsset
            from tests.test_smu_project_inventory import _OLD_SCD
            assert os.environ["USE_MOCK_INSTRUMENTS"]=="true"
            assert run_bootstrap_on_startup(SessionLocal)
            categories=db.query(InstrumentCategory).all()
            assert categories
            for category in categories:
                category.driver_mode="mock"
            db.commit()
            seed_source(db)
            db.add(ChannelAsset(name="未登记的正式四发两收工程",source_type="vendor_file",
                allowed_targets=["vendor_file"],associated_file_path="formal.smu",center_frequency_hz=3600000000,
                payload={"scd_config":dict(_OLD_SCD,mimo="4x2"),"smu_project_truth":{
                    "schema_version":1,"primary_group":0,"sha256":"ab"*32,"size_bytes":17,
                    "instrument_path":"formal.smu","center_frequencies_hz":{"0":3600000000}}}))
            db.commit()

        previous_lifespan=app.router.lifespan_context
        @asynccontextmanager
        async def verified_mock_runtime(app):
            async with previous_lifespan(app) as state:
                drivers=get_hal_service().drivers
                assert {"baseStation","channelEmulator"} <= drivers.keys()
                assert all(is_mock_driver(driver) for driver in drivers.values())
                yield state

        app.router.lifespan_context=verified_mock_runtime
        serve(seed_history=seed_isolated)
    else:
        main()
