"""通过操作者可见控件下载构建资料、检查原波形，再交回隔离模拟设备的结果。"""

from hashlib import sha256
import json
import re
from zipfile import ZipFile
from playwright.sync_api import expect
from vrt_cdl_workflow import select


def build_in_browser(page, scene, lab_name, asset, vendor_file, dependency, temporary):
    ota = scene["mode"] == "ota"
    print("浏览器正在核对", scene["mode"], flush=True)
    if scene["project_id"][:8] not in page.get_by_role("textbox",name="测试信道",exact=True).input_value():
        select(page, page, "测试信道", re.compile(scene["project_id"][:8]))
    if "Highway High Speed" not in page.get_by_role("textbox", name="本次测试场景", exact=True).input_value():
        select(page, page, "本次测试场景", re.compile("Highway High Speed"))
    select(page, page, "实验室", lab_name)
    panel = page.get_by_text("为所选实验室准备 PROPSIM 构建资料", exact=True).locator(
        ".."
    )
    panel.locator(":scope > summary").click()
    if not ota:
        select(page, panel, "构建使用的传导接线", re.compile("四发两收完整接线"))
    panel.get_by_label("本次构建带宽（MHz）", exact=True).fill("40")
    panel.get_by_role("button", name="核对波形、实验室接线和校准范围").click()
    expect(panel.get_by_text(re.compile("待 PROPSIM 构建"))).to_be_visible()
    with page.expect_download() as downloaded:
        panel.get_by_role("button", name="下载 PROPSIM 构建资料").click()
    with ZipFile(downloaded.value.path()) as archive:
        manifest = json.loads(archive.read("build-manifest.json"))
        assert not manifest["hardware_verified"] and not manifest["smu_built"]
        assert (
            manifest["source_sha256"] == scene["source_sha256"]
            and manifest["version"] == scene["version"]
        )
        assert len(manifest["routes"]) == (128 if ota else 8)
        for row in manifest["routes"]:
            assert (
                sha256(archive.read("ASC/" + row["file"])).hexdigest() == row["sha256"]
            )
    panel.get_by_text("登记已有构建结果并返回测试准备", exact=True).click()
    select(page, panel, "已扫描的设备文件", re.compile(asset))
    result = dict(
        status="built",
        handoff_sha256=manifest["handoff_sha256"],
        evidence="隔离模拟结果，供浏览器回归使用",
        asset_sha256=sha256(vendor_file.read_bytes()).hexdigest(),
        dependencies_complete=True,
        dependencies=[
            dict(
                file=dependency.name, sha256=sha256(dependency.read_bytes()).hexdigest()
            )
        ],
    )
    receipt = temporary / ("模拟构建结果-" + scene["mode"] + ".json")
    receipt.write_text(
        json.dumps({**result, "handoff_sha256": "0" * 64}, ensure_ascii=False)
    )
    chooser = panel.locator("input[type=file]")
    chooser.set_input_files(receipt)
    panel.get_by_role("button", name="核对并登记构建结果").click()
    expect(panel.get_by_role("alert").filter(has_text="构建资料不一致")).to_be_visible()
    original = dependency.read_bytes()
    dependency.unlink()
    try:
        missing = temporary / ("缺配套-" + scene["mode"] + ".json")
        missing.write_text(json.dumps(result, ensure_ascii=False))
        chooser.set_input_files(missing)
        panel.get_by_role("button", name="核对并登记构建结果").click()
        expect(
            panel.get_by_role("alert").filter(
                has_text="缺少配套文件 " + dependency.name
            )
        ).to_be_visible()
    finally:
        dependency.write_bytes(original)
    original = vendor_file.read_bytes()
    vendor_file.write_bytes(original + b";changed")
    try:
        changed = temporary / ("同名替换-" + scene["mode"] + ".json")
        changed.write_text(json.dumps(result, ensure_ascii=False))
        chooser.set_input_files(changed)
        panel.get_by_role("button", name="核对并登记构建结果").click()
        expect(
            panel.get_by_role("alert").filter(has_text="与扫描记录不一致")
        ).to_be_visible()
    finally:
        vendor_file.write_bytes(original)
    receipt = temporary / ("正确模拟构建结果-" + scene["mode"] + ".json")
    receipt.write_text(json.dumps(result, ensure_ascii=False))
    chooser.set_input_files(receipt)
    with page.expect_response(
        lambda r: r.url.endswith("/propsim-build/return")
    ) as registered:
        panel.get_by_role("button", name="核对并登记构建结果").click()
    assert registered.value.ok, registered.value.text()
    expect(page.get_by_text(re.compile("已登记设备文件与配套文件"))).to_be_visible()
    return manifest
