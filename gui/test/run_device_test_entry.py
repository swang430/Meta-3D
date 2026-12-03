"""从原始 MPDB 入库记录，实际走过缺设备工程、登记、选择准备与模拟报告。"""

import json
import re
from hashlib import sha256
from zipfile import ZipFile
from playwright.sync_api import expect
from pypdf import PdfReader
from propsim_build_workflow import build_in_browser
from run_propsim_build import main
from vrt_cdl_workflow import select


def go_to_source(page, mpdb_zip, scene):
    page.get_by_role("tab", name="信道工作台").click()
    page.locator("label").get_by_text("RT 动态", exact=True).click()
    panel = page.get_by_role("heading", name="从 MPDB 创建信道工程").locator(
        "xpath=../.."
    )
    with page.expect_response(
        lambda r: r.url.endswith("/mpdb-projects/import"), timeout=90000
    ) as source:
        panel.locator("input[type=file]").first.set_input_files(mpdb_zip)
    assert source.value.json()["source_sha256"] == scene["source_sha256"]
    if scene["mode"] == "ota":
        panel.get_by_text("空口（OTA）", exact=True).click()
    return panel


def run_simulated(page, scene, root):
    select(page, page, "测试信道", re.compile(scene["project_id"][:8]))
    if (
        "Highway High Speed"
        not in page.get_by_role(
            "textbox", name="本次测试场景", exact=True
        ).input_value()
    ):
        select(page, page, "本次测试场景", re.compile("Highway High Speed"))
    select(page, page, "实验室", "隔离模拟实验室")
    page.get_by_role("button", name="配置本次传导测试", exact=True).click()
    dialog = page.get_by_role("dialog", name="传导测试准备与执行")
    with ZipFile(
        root
        / "channels"
        / "road-scenes"
        / scene["source_sha256"]
        / scene["version"]
        / "project.zip"
    ) as archive:
        links = {
            r["file"]: r["sha256"]
            for r in json.loads(archive.read("manifest.json"))["links"]
        }
    dialog.get_by_label("调整本次网络、终端、业务和指标").check()
    # 工程载频取自原包；本次网络采用相符的频段。
    dialog.get_by_label("本次频段").fill("n41")
    dialog.get_by_label("从起点开始模拟播放的秒数", exact=False).fill("1")
    with page.expect_response(
        lambda r: r.url.endswith("/conducted/executions") and r.request.method == "POST"
    ) as response:
        dialog.get_by_role("button", name="保存准备记录").click()
    record = response.value.json()
    snapshot = record["config"]["conducted"]
    assert snapshot["ready"], snapshot["reasons"]
    assert (
        snapshot["binding"]["execution_mode"] == "simulated"
        and len(snapshot["port_mapping"]) == 8
    )
    assert snapshot["playback"]["package_sha256"] == scene["package_sha256"]
    assert snapshot["playback"]["source_frames"] == scene["source_frames"]
    assert {row["file"]: row["sha256"] for row in snapshot["asset"]["links"]} == links
    dialog.get_by_role("button", name="启动传导测试", exact=True).click()
    expect(
        dialog.get_by_text(re.compile(r"执行编号 .+ · 服务端状态 执行完成"))
    ).to_be_visible(timeout=60000)
    with page.expect_response(
        lambda r: r.url.endswith("/" + record["execution_id"] + "/report")
    ) as response:
        dialog.get_by_role("button", name="查看报告", exact=True).click()
    report = response.value.json()
    assert report["overall_result"] == "undetermined" and report["pass_rate"] is None
    assert report["conducted_setup"]["port_mapping"] == snapshot["port_mapping"]
    assert report["conducted_setup"]["road_project"] == snapshot["road_project"]
    assert report["observations"] and all(
        row["provenance"] in ("simulated", "unverified")
        for row in report["observations"]
    )
    page.keyboard.press("Escape")
    dialog.get_by_role("button", name="归档报告", exact=True).click()
    with page.expect_download() as download:
        dialog.get_by_role("link", name="下载归档报告").click()
    assert "未判定" in PdfReader(download.value.path()).pages[0].extract_text()


def workflow(page, url, mpdb_zip, root, scenes):
    page.goto(url)
    page.get_by_role("tab", name="信道工作台").click()
    page.locator("label").get_by_text("厂商文件", exact=True).click()
    page.get_by_role("button", name="查看工程详情 · 模拟构建文件 另一份传导").click()
    page.get_by_role("button", name="查看独立设备工程的测试条件").click()
    expect(page.get_by_role("textbox", name="测试信道", exact=True)).to_have_value(
        "模拟构建文件 另一份传导"
    )
    expect(
        page.get_by_text("尚无可核对的实验室配置或 MPDB 来源。", exact=False)
    ).to_be_visible()
    for scene in sorted(scenes, key=lambda row: row["mode"]):
        mode = scene["mode"]
        panel = go_to_source(page, mpdb_zip, scene)
        panel.get_by_role(
            "button", name=re.compile("为所选实验室准备构建.*" + scene["version"][:12])
        ).click()
        build_in_browser(
            page,
            scene,
            "隔离模拟实验室",
            "模拟构建文件 " + mode,
            root / "vendor" / (mode + ".smu"),
            root / "vendor" / "模拟配套文件.bin",
            root,
        )
        if mode == "conducted":
            panel = page.get_by_text(
                "为所选实验室准备 PROPSIM 构建资料", exact=True
            ).locator("..")
            select(
                page, panel, "已扫描的设备文件", re.compile("模拟构建文件 另一份传导")
            )
            receipt = json.loads((root / "正确模拟构建结果-conducted.json").read_text())
            receipt["asset_sha256"] = sha256(
                (root / "vendor" / "另一份传导.smu").read_bytes()
            ).hexdigest()
            alternate = root / "另一份设备回执.json"
            alternate.write_text(json.dumps(receipt))
            panel.locator("input[type=file]").set_input_files(alternate)
            with page.expect_response(
                lambda r: r.url.endswith("/propsim-build/return")
            ) as registered:
                panel.get_by_role("button", name="核对并登记构建结果").click()
            assert registered.value.ok, registered.value.text()
        page.get_by_role("button", name="用刚登记的设备工程准备测试").click()
        dialog = page.get_by_role("dialog", name="传导测试准备与执行" if mode == "conducted" else "辐射测试准备与执行")
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="更换测试信道", exact=True).click()
        panel = go_to_source(page, mpdb_zip, scene)
        matches = panel.get_by_role("button", name="用此实验室配置准备测试")
        expect(matches).to_have_count(2 if mode == "conducted" else 1)
        file_name = "另一份传导" if mode == "conducted" else mode
        config = panel.get_by_text(
            re.compile("^模拟构建文件 " + file_name + " ·")
        ).locator("..")
        config.get_by_role("button", name="用此实验室配置准备测试").click()
        select(page, page, "本次测试场景", re.compile("Highway High Speed"))
        with page.expect_response(
            lambda r: r.url.endswith("/" + mode + "/prepare")
        ) as response:
            page.get_by_role("button", name="用此信道准备测试", exact=True).click()
        assert response.value.ok, (
            response.value.status,
            response.value.text(),
            (root / "模拟实验室.log").read_text(errors="replace")[-5500:],
        )
        state = response.value.json()
        assert (
            response.value.ok
            and state["device_configuration_key"]
            and state["road_project"]["version"] == scene["version"]
        ), state
        assert (
            state["asset"]["sha256"]
            == sha256((root / "vendor" / (file_name + ".smu")).read_bytes()).hexdigest()
        ), state
        assert state["asset"].get("mock_only") is not True and not state["ready"], state
        dialog = page.get_by_role("dialog")
        assert (
            dialog.get_by_label("实验室", exact=True).input_value() == "隔离模拟实验室"
        )
        expect(
            dialog.get_by_role(
                "button", name="启动辐射测试" if mode == "ota" else "启动传导测试"
            )
        ).to_be_disabled()
        dependency = root / "vendor" / "模拟配套文件.bin"
        original = dependency.read_bytes()
        dependency.unlink()
        try:
            with page.expect_response(
                lambda r: (
                    r.url.endswith("/" + mode + "/executions")
                    and r.request.method == "POST"
                )
            ) as saved:
                dialog.get_by_role("button", name="保存准备记录", exact=True).click()
            assert saved.value.ok, saved.value.text()
            changed = saved.value.json()["config"][mode]
            assert not changed["ready"] and any(
                "缺少配套文件" in reason for reason in changed["reasons"]
            ), changed
            expect(
                dialog.get_by_role(
                    "button", name="启动辐射测试" if mode == "ota" else "启动传导测试"
                )
            ).to_be_disabled()
        finally:
            dependency.write_bytes(original)
        page.keyboard.press("Escape")
    page.get_by_role("tab", name="信道工作台").click()
    page.locator("label").get_by_text("厂商文件", exact=True).click()
    page.get_by_role("button", name="查看工程详情 · 模拟构建文件 conducted").click()
    page.get_by_role("dialog").get_by_role(
        "button", name="用此实验室配置准备测试"
    ).click()
    expect(page.get_by_text("本次使用 隔离模拟实验室", exact=False)).to_be_visible()
    run_simulated(page, next(s for s in scenes if s["mode"] == "conducted"), root)


if __name__ == "__main__":
    main(workflow)
