"""从 gui/ 运行 python3 test/run_vrt_port_rehearsal.py。需 Chrome、Playwright 和 pypdf。
使用全新临时库和合成的 B41 设备工程登记，不读取现场工程。所有写入均在隔离环境。
"""
import os
import re
import sys
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def serve():
    root = Path(sys.argv[1]).resolve()
    target = root / "lab.sqlite"
    if (target.exists() or os.environ["DATABASE_URL"] != "sqlite:///" + str(target)
            or os.environ["USE_MOCK_INSTRUMENTS"] != "true"):
        raise RuntimeError("必须使用全新模拟库。")
    import uvicorn
    from app.main import app
    from app.db.database import init_db, SessionLocal
    from app.models.channel_asset import ChannelAsset
    from app.models.instrument import InstrumentCategory, InstrumentConnection, InstrumentModel
    from app.models.lab_profile import LabProfile
    from app.api.road_test_conducted import _topology_ports, _wiring_digest
    from app.schemas.road_test import TopologyCreate
    from app.services.bootstrap import run_bootstrap_on_startup
    from app.services.instrument_hal_service import get_hal_service, is_mock_driver
    from app.services.road_test.network_topology_service import network_topology_service
    from app.services.smu_project_inventory import scan_smu_projects, _project_truth
    from tests.test_p2_44_base_station_binding_resolver import _cmw_profile
    from tests.test_smu_project_inventory import _OLD_SCD, _write_smu

    init_db()
    assert run_bootstrap_on_startup(SessionLocal)
    fixtures = root / "offline"
    fixtures.mkdir()
    _write_smu(fixtures / "port-check.smu",
               "[Offline Test Fixture]\nDescription=Software acceptance only - never load on instruments\n"
               "[Channel Group 0]\nCenterFrequency=2565000000 Hz\n")
    scan = dict(local_mount_root=str(fixtures), instrument_root=r"D:\simulation")
    item, = scan_smu_projects(fixtures, scan["instrument_root"]).items
    assert item.status == "ok"
    with SessionLocal() as db:
        for category in db.query(InstrumentCategory):
            category.driver_mode = "mock"
        bindings = []
        for key, model_name in (("baseStation", "CMW500"), ("channelEmulator", "PROPSIM F64")):
            category = db.query(InstrumentCategory).filter_by(category_key=key).one()
            model = db.query(InstrumentModel).filter_by(category_id=category.id, model=model_name).one()
            connection = db.query(InstrumentConnection).filter_by(category_id=category.id).one()
            category.selected_model_id = model.id
            connection.controller_ip = "127.0.0.1"
            connection.endpoint = f"TCPIP0::127.0.0.1::{connection.port}::SOCKET"
            if key == "baseStation":
                profile = _cmw_profile("RF3C")
                profile["lte_2x2_internal_route"]["tx1_connector"] = "RF1O"
                connection.connection_params = {"base_station_adapter_profile": profile}
            else:
                connection.connection_params = {"smu_project_scan": scan}
                owner = dict(instrument_connection_id=connection.id, instrument_model_id=model.id)
            bindings.append(dict(category_id=str(category.id), instrument_model_id=str(model.id),
                                 connection_endpoint=connection.endpoint, driver_mode="mock", role=key))
        topology = network_topology_service.create(db, TopologyCreate(
            name="四根模拟电缆", topology_type="MIMO_2x2",
            base_station=dict(device_id="bs", model="CMW500", tx_ports=2, max_bandwidth_mhz=20),
            channel_emulator=dict(device_id="ce", model="PROPSIM F64", input_ports=2, output_ports=2),
            dut=dict(device_id="dut", model="模拟终端", antenna_ports=2),
            connections=[dict(connection_id=f"{a}-{p}", source_device_id=a, source_port=p,
                              target_device_id=b, target_port=p, cable_type="custom", cable_length_m=None,
                              loss_db=None if (a, p) == ("bs", 1) else 0.5, compensate_loss=False)
                         for a, b in (("bs", "ce"), ("ce", "dut")) for p in (1, 2)]))
        asset = ChannelAsset(**owner, name="演练测试夹具.smu", source_type="vendor_file",
            allowed_targets=["vendor_file"], associated_file_path=item.instrument_path, center_frequency_hz=2565000000,
            bandwidth_mhz=100, payload={"scd_config": dict(_OLD_SCD, mimo="2x2", band="N41", arfcn=513000),
            "smu_project_truth": _project_truth(item)})
        db.add(asset)
        db.flush()
        tid, digest = str(topology.id), _wiring_digest(topology)
        db.add(LabProfile(name="隔离的模拟演练实验室", instrument_bindings=bindings, extra_metadata={
            "current_conducted_topology": tid, "conducted_wirings": {tid: digest},
            "vrt_conducted": [dict(kind="smu", asset_id=str(asset.id), sha256=item.sha256, direction="downlink",
                                   device_ports_registered=True, port_mapping=_topology_ports(topology),
                                   scenario_id="highway-high-speed-001", topology_id=tid, topology_sha256=digest)]}))
        db.commit()
    startup = app.router.lifespan_context

    @asynccontextmanager
    async def check(application):
        async with startup(application) as state:
            drivers = get_hal_service().drivers
            if not ({"channelEmulator", "baseStation"} <= drivers.keys() and all(map(is_mock_driver, drivers.values()))):
                raise RuntimeError("不能确认全部为模拟驱动，拒绝启动回归。")
            yield state

    app.router.lifespan_context = check
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[2]))


def exercise(page, url):
    from playwright.sync_api import expect
    from pypdf import PdfReader
    from vrt_cdl_workflow import select

    page.goto(url)
    page.get_by_role("tab", name="测试管理", exact=True).click()
    page.get_by_role("tab", name="虚拟路测").click()
    card = page.locator(".mantine-Card-root").filter(has_text="Highway High Speed")
    card.get_by_role("button", name="准备测试", exact=True).click()
    page.get_by_role("button", name="传导测试", exact=True).click()
    select(page, page, "测试信道", re.compile("演练测试夹具"))
    page.get_by_role("button", name="用此实验室配置准备测试").click()
    dialog = page.get_by_role("dialog", name="传导测试准备与执行")
    dialog.get_by_label("调整本次网络、终端、业务和指标").check()
    select(page, dialog, "本次基站协议", "4G LTE")
    dialog.get_by_label("本次频段").fill("B41")
    dialog.get_by_label("本次带宽（MHz）").fill("20")
    dialog.get_by_label("中心频率（MHz）", exact=True).fill("2565")
    dialog.get_by_label("本次改为测量 CMW500 仪表下行吞吐").check()
    dialog.get_by_label("CMW500 下行参考信号功率").fill("-75")
    dialog.get_by_label("每个独立吞吐测量窗口的 LTE 子帧数").fill("1000")
    select(page, dialog, "LTE 传输模式", "TM3（开环空间复用）")
    select(page, dialog, "LTE TDD 上下行子帧配置（0–6）", "配置 2")
    select(page, dialog, "LTE TDD 特殊子帧配置（0–7）", "配置 7")
    select(page, dialog, "参考测量信道版本（RMC 版本）", "版本 1")
    dialog.get_by_role("button", name="模拟端口校准").click()
    modal = page.get_by_role("dialog", name="模拟端口校准")
    preview = modal.get_by_role("button", name="预览模拟校准")
    save = modal.get_by_role("button", name="保存演练记录")
    preview.click()
    expect(modal.get_by_text("未生成", exact=True)).to_be_visible()
    expect(save).to_be_disabled()
    modal.get_by_label("bs-1 本次模拟损耗（dB）").fill("3")
    preview.click()
    expect(modal.get_by_text("-3.1、-3.05、-3、-2.95、-2.9", exact=True)).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/conducted/rehearsals")) as stored:
        save.click()
    record = stored.value.json()
    assert len(record["rows"]) == 4 and record["formal_eligible"] is False
    modal.get_by_role("button", name="本次执行引用这条演练记录").click()
    expect(dialog.get_by_text("本次引用的模拟端口演练：" + record["id"])).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/conducted/executions")) as prepared:
        dialog.get_by_role("button", name="保存准备记录").click()
    setup = prepared.value.json()["config"]["conducted"]
    assert setup["binding"]["execution_mode"] == "simulated" and setup["simulated_calibration"] == record
    dialog.get_by_role("button", name="启动传导测试").click()
    expect(dialog.get_by_text(re.compile("执行编号 .+ · 服务端状态 执行完成"))).to_be_visible(timeout=120000)
    dialog.get_by_role("button", name="归档报告").click()
    with page.expect_download() as downloaded:
        dialog.get_by_role("link", name="下载归档报告").click()
    text = "".join("".join(p.extract_text().split()) for p in PdfReader(downloaded.value.path()).pages)
    for phrase in (record["id"], record["sha256"], "手填模拟值", "拓扑设定", "非实测", "未判定"):
        assert phrase in text, phrase
    check_report(page, url, record)


def check_report(page, url, record):
    import csv
    from playwright.sync_api import expect
    from pypdf import PdfReader

    # 两次重开，从两个入口读到同一原始编号；不依赖上一页的预览或执行缓存。
    for entry, kind in (("校准记录", "CSV"), ("报告与证书", "PDF")):
        page.goto(url)
        page.get_by_role("tab", name="系统校准", exact=True).click()
        page.get_by_role("tab", name=entry, exact=True).click()
        area = page.get_by_test_id("rehearsal-reports")
        area.get_by_role("button", name="查看演练 " + record["id"]).click()
        detail = area.get_by_test_id("rehearsal-detail")
        expect(detail).to_contain_text(record["scope"]["asset"]["name"])
        expect(detail).to_contain_text("工程文件摘要（SHA-256）：" + record["scope"]["asset"]["sha256"])
        expect(detail).to_contain_text("演练摘要：" + record["sha256"])
        expect(detail).to_contain_text(record["sha256"])
        expect(detail).to_contain_text("手填模拟值")
        expect(detail).to_contain_text("拓扑设定")
        with page.expect_download() as received:
            detail.get_by_role("link", name="下载 " + kind).click()
        path = received.value.path()
        if kind == "CSV":
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.DictReader(stream))
            assert len(rows) == 20 and all(row["record_id"] == record["id"]
                                           and row["formal_eligible"] == "false" for row in rows)
            assert [float(r["received_dbm"]) for r in rows[:5]] == [-3.1, -3.05, -3, -2.95, -2.9]
        else:
            pages = PdfReader(path).pages
            assert pages and all("模拟演练，非实测，不是校准证书" in p.extract_text() for p in pages)
    expect(page.get_by_test_id("legacy-system-certificates")).to_contain_text("暂无旧证书")


def main():
    from playwright.sync_api import sync_playwright
    from run_vrt_cdl import API, GUI, local_service

    with TemporaryDirectory(prefix="port-rehearsal-") as tmp, ExitStack() as stack:
        root = Path(tmp).resolve()
        env = {**os.environ, "DATABASE_URL": "sqlite:///" + str(root/"lab.sqlite"), "USE_MOCK_INSTRUMENTS": "true",
               "AUTH_MODE": "disabled", "LOG_DIR": str(root/"logs"), "PYTHONPATH": str(API),
               "META3D_CHANNEL_DATA_DIR": str(root/"channels")}
        api = local_service(stack, root, "模拟实验室", env,
            [os.environ.get("API_PYTHON", str(API/".venv/bin/python")), __file__, tmp], root, "/api/openapi.json")
        url = local_service(stack, root, "浏览器界面", {**env, "PC06A1_API_TARGET": api, "VRT_VITE_CACHE": str(root/"vite")},
            [str(GUI/"node_modules/.bin/vite"), "--config", "test/pc06a1Vite.config.mjs", "--configLoader", "runner",
             "--port"], GUI, "/")
        with sync_playwright() as runner:
            browser = runner.chromium.launch(channel="chrome", headless=False)
            try:
                exercise(browser.new_page(), url)
            finally:
                browser.close()


if __name__ == "__main__":
    serve() if len(sys.argv) > 1 else main()
