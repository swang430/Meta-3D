"""标准 CDL-C 的工作台与高速道路验收。传入实际页面，不拦截接口。"""
import hashlib
import json
import math
import re
from zipfile import ZipFile

from playwright.sync_api import expect


def workstation(page):
    page.get_by_role("tab", name="信道工作台").click()
    page.locator("label").get_by_text("标准 3GPP", exact=True).click()
    return page.get_by_role("button", name="生成并保存标准 CDL-C 传导工程", exact=True)


def generate_project(page, name):
    button = workstation(page)
    expect(button).to_be_visible()
    delay = page.get_by_label("目标均方根时延扩展（ns）", exact=True)
    expect(delay).to_have_value("300")
    delay.fill("150")
    expect(delay).to_have_value("150")
    delay.fill("300")
    page.get_by_label("工程名称", exact=True).fill(name)
    page.get_by_label("车速（km/h）", exact=True).fill("120")
    page.get_by_label("播放时长（秒）", exact=True).fill("66.6")
    with page.expect_response(lambda r: r.url.endswith("/standard-cdl-projects") and
                              r.request.method == "POST", timeout=240_000) as generated:
        button.click()
    response = generated.value
    assert response.status == 201, response.text()[:1000]
    scene = response.json()
    assert scene["mode"] == "conducted" and scene["name"] == name
    assert scene["carrier_hz"] == 3_500_000_000
    assert len(scene["tx_ports"]) == 4 and len(scene["rx_ports"]) == 2
    assert re.fullmatch(r"[0-9a-f]{64}", scene["package_sha256"])
    return scene


def verify_original_package(path, scene, spread_ns=300, speed_kmh=120, duration_s=66.6):
    """独立读取本轮工作台实际生成的包；不以接口自己报告的摘要代替读文件。"""
    with path.open("rb") as original:
        digest = hashlib.sha256()
        for block in iter(lambda: original.read(1 << 20), b""):
            digest.update(block)
    assert digest.hexdigest() == scene["package_sha256"]
    expected_ports = {(tx, rx) for tx in range(4) for rx in range(2)}
    with ZipFile(path) as package:
        manifest = json.loads(package.read("manifest.json"))
        links = manifest["links"]
        assert len(links) == 8 and {(row["tx"], row["rx"]) for row in links} == expected_ports
        assert {name for name in package.namelist() if name.endswith(".asc")} == {r["file"] for r in links}
        clock = set()
        digests = set()
        for link in links:
            with package.open(link["file"]) as stream:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(1 << 20), b""):
                    digest.update(block)
                assert digest.hexdigest() == link["sha256"]
                digests.add(digest.hexdigest())
            with package.open(link["file"]) as stream:
                header = {}
                for line in stream:
                    if line.strip() == b"***** Tap data *****":
                        break
                    words = line.split()
                    if len(words) == 2:
                        header[words[1]] = words[0]
                count = int(header[b"CIRs"])
                rate = float(header[b"CIR_Update_Rate"])
                clock.add((count, rate))
                assert int(header[b"Taps/CIR"]) == 24
                assert float(header[b"Carrier_Frequency"]) == 3.5e9
                assert rate > 2 * 3.5e9 * (speed_kmh / 3.6) / 299_792_458
                assert (count - 1) / rate >= duration_s - 1e-7
                line = stream.readline()
                if line.lstrip().startswith(b"Delay"):
                    line = stream.readline()
                first = [float(v) for v in line.split()]
                second = [float(v) for v in stream.readline().split()]
                assert len(first) == len(second) == 72 and all(map(math.isfinite, first + second))
                # TR 38.901 表 7.7.1-3，第二簇与最后一簇；文件可以按时延重排。
                delays = first[::3]
                assert any(math.isclose(d, .2099 * spread_ns, abs_tol=1e-3) for d in delays)
                assert math.isclose(max(delays), 8.6523 * spread_ns, abs_tol=1e-3)
                assert delays == second[::3] and first != second
                assert 2 + sum(1 for row in stream if row.strip()) == count
        assert len(clock) == 1 and len(digests) == 8
    return manifest


def run_and_archive(page, dialog, scene, links, lab_id):
    """仅允许八路文件、工程版本、实验室及模拟驱动全匹配时按启动。"""
    with page.expect_response(lambda r: r.url.endswith("/conducted/executions") and
                              r.request.method == "POST", timeout=120_000) as saved:
        dialog.get_by_role("button", name="保存准备记录").click()
    assert saved.value.status == 201, saved.value.text()[:1000]
    record = saved.value.json()
    snapshot = record["config"]["conducted"]
    assert snapshot["lab_profile_id"] == lab_id and record["scenario_id"] == "highway-high-speed-001"
    assert snapshot["ready"] and snapshot["binding"]["execution_mode"] == "simulated"
    assert snapshot["asset"]["mock_only"] is True
    assert snapshot["playback"]["package_sha256"] == scene["package_sha256"]
    assert snapshot["road_project"]["version"] == scene["version"]
    assert snapshot["road_project"]["source_sha256"] == scene["source_sha256"]
    assert len(snapshot["port_mapping"]) == 8
    assert {x["file"]: x["sha256"] for x in snapshot["asset"]["links"]} == {
        x["file"]: x["sha256"] for x in links}
    assert snapshot["playback"]["duration_s"] >= 66.6 - 1e-7
    execution = record["execution_id"]
    dialog.get_by_role("button", name="启动传导测试", exact=True).click()
    expect(dialog.get_by_text(f"执行编号 {execution} · 服务端状态 执行完成")).to_be_visible(timeout=180_000)
    with page.expect_response(lambda r: r.url.endswith("/" + execution + "/report")) as reported:
        dialog.get_by_role("button", name="查看报告", exact=True).click()
    assert reported.value.ok
    report = reported.value.json()
    assert report["conducted_setup"]["road_project"] == snapshot["road_project"]
    assert report["conducted_setup"]["playback"]["package_sha256"] == scene["package_sha256"]
    assert report["conducted_setup"]["playback"]["model_settings"] == scene["model_settings"]
    assert report["overall_result"] == "undetermined" and report["pass_rate"] is None
    assert report["observations"] and all(x["provenance"] in ("simulated", "unverified")
                                          for x in report["observations"])
    expect(page.get_by_role("dialog", name="测试报告", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    with page.expect_response(lambda r: r.url.endswith("/" + execution + "/archive-report")) as archived:
        dialog.get_by_role("button", name="归档报告", exact=True).click()
    assert archived.value.ok, archived.value.text()[:1000]
    receipt = archived.value.json()
    assert receipt["status"] == "completed"
    link = dialog.get_by_role("link", name="下载归档报告")
    expect(link).to_have_attribute("href", "/api/v1/reports/" + receipt["id"] + "/download")
    with page.expect_download() as downloaded:
        link.click()
    return record, report, receipt, downloaded.value


def select_highway(page, scene, lab_name, picker_capture=None):
    page.get_by_role("tab", name="测试管理", exact=True).click()
    page.get_by_role("tab", name="虚拟路测", exact=True).click()
    page.get_by_role("button", name="选择测试信道", exact=True).click()
    for field, text in (("测试信道", scene["name"]), ("本次测试场景", "Highway High Speed")):
        picker = page.get_by_role("textbox", name=field, exact=True)
        picker.click()
        picker.fill(text)
        if field == "本次测试场景":
            option = page.get_by_role("option", name=re.compile(re.escape(text)))
        else:
            option = page.get_by_role("option", name=re.compile(
                re.escape(text) + ".*" + re.escape(scene["project_id"][:8]), re.S))
            expect(option).to_have_count(1)
            label = option.inner_text()
            assert re.search(r"(?:3\.5\s*GHz|3500\s*MHz)", label, re.I), label
            assert re.search(r"300(?:\.0+)?\s*ns", label), label
            if scene.get("generated_at"):
                assert "生成时间未记录" not in label and "生成时间" in label, label
            else:
                assert "生成时间未记录" in label and "本机文件修改时间" in label, label
            if picker_capture:
                picker_capture.with_suffix(".json").write_text(json.dumps({
                    "selected": label,
                    "matching_options": page.get_by_role("option", name=re.compile(re.escape(text))).all_inner_texts(),
                }, ensure_ascii=False, indent=2), encoding="utf-8")
                page.screenshot(path=str(picker_capture))
        option.click()
    page.get_by_role("textbox", name="实验室", exact=True).click()
    page.get_by_role("option", name=lab_name, exact=True).click()
    page.get_by_role("button", name="配置本次传导测试", exact=True).click(timeout=120_000)
    dialog = page.get_by_role("dialog", name="传导测试准备与执行", exact=True)
    # 显式选择本轮 3500 MHz，只覆盖本次执行，不改道路场景模板。
    dialog.get_by_label("调整本次网络、终端、业务和指标").check()
    dialog.get_by_label("中心频率（MHz）", exact=True).fill("3500")
    return dialog
