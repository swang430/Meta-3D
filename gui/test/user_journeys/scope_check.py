"""额外核对模拟校准范围；与原始 MPDB 空口验收分别记分。"""

import re

from playwright.sync_api import expect
from tasks import button, case_library, choose, tab


def create_standard(page, run):
    tab(page, "信道工作台")
    button(page, "新建").click()
    dlg = page.get_by_role("dialog", name="新建信道资产")
    dlg.get_by_label("名称", exact=False).first.fill("两频段模拟参考")
    dlg.get_by_label("CDL 模型名", exact=False).fill("UMa CDL-C NLOS")
    with page.expect_response(
        lambda r: r.request.method == "POST" and "/channel-assets" in r.url
    ) as saved:
        button(dlg, "创建").click()
    assert saved.value.ok, saved.value.text()
    return saved.value.json()["id"]


def prepare(page, freq):
    case_library(page)
    tab(page, "虚拟路测")
    button(page, "选择测试信道").click()
    page.locator("label").get_by_text("OTA", exact=True).click()
    choose(page, page, "测试信道", "两频段模拟参考")
    choose(page, page, "本次测试场景", re.compile("3GPP UMa Handover"))
    button(page, "用此信道准备测试").click()
    dlg = page.get_by_role("dialog", name="辐射测试准备与执行")
    choose(page, dlg, "实验室", "双频段模拟实验室")
    expect(
        dlg.get_by_text(re.compile(r"场景版本 .*实验室 双频段模拟实验室"))
    ).to_be_visible()
    choose(page, dlg, "暗室", "八端口模拟暗室")
    expect(
        dlg.get_by_text(re.compile(r"场景版本 .*暗室 八端口模拟暗室"))
    ).to_be_visible()
    dlg.get_by_label("调整本次网络、终端、业务和指标").check()
    dlg.get_by_label("本次频段").fill("n78" if freq == 3500 else "n3")
    dlg.get_by_label("中心频率（MHz）", exact=True).fill(str(freq))
    dlg.get_by_label("本次带宽（MHz）").fill("20")
    choose(page, dlg, "标准 CDL 发射基站", re.compile("Base Station 1"))
    return dlg


def wiring_change(page, run):
    dlg = prepare(page, 3500)
    selected = dlg.get_by_role("textbox", name="本次使用的暗室校准")
    expect(selected).to_have_value(re.compile("3500 MHz 八端口参考"))
    panel = dlg.locator("details").filter(has_text="核对或修改暗室探头接线")
    panel.locator("summary").click()
    choose(page, panel, "修改所选暗室的探头", re.compile(r"^#1 · V · 输出口 1$"))
    panel.get_by_label("半径（米）").fill("4.2")
    button(panel, "保存并启用此暗室接线").click()
    expect(
        dlg.get_by_text("输出口 1 的探头接线与校准登记不同", exact=False).first
    ).to_be_visible()
    expect(selected).to_have_value("")
    return "模拟暗室输出口 1 的位置变化，原校准不可选，准备页指出具体端口"


def cdl_scope(page, run, freq):
    dlg = prepare(page, freq)
    if freq == 1842:
        expect(dlg.get_by_text("校准未覆盖", exact=False).first).to_be_visible()
        run.capture(page, "other-band")
    panel = dlg.locator("details").filter(has_text="登记这套接线的模拟校准范围")
    panel.locator("summary").click()
    name = f"{freq} MHz 八端口参考"
    for label, value in [
        ("模拟校准名称", name),
        ("最低频率（MHz）", freq - 20),
        ("最高频率（MHz）", freq + 20),
        ("支持带宽（MHz）", 20),
        ("测试区直径（米）", 2),
        ("模拟校准有效至（本地时间）", "2099-11-01T12:00"),
    ]:
        panel.get_by_label(label).fill(str(value))
    if freq == 3500:
        cutoff = panel.get_by_label("模拟校准有效至（本地时间）")
        cutoff.fill("2000-01-01T12:00")
        button(panel, "保存模拟校准").click()
        expect(panel.get_by_text("模拟校准已过期", exact=False)).to_be_visible()
        run.capture(page, "expired-calibration")
        cutoff.fill("2099-11-01T12:00")
    button(panel, "保存模拟校准").click()
    expect(dlg.get_by_role("textbox", name="本次使用的暗室校准")).to_have_value(
        re.compile(name)
    )
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/ota/executions"),
        timeout=120000,
    ) as saved:
        button(dlg, "保存准备记录").click()
    assert saved.value.ok, saved.value.text()
    record = saved.value.json()
    snap = record["config"]["ota"]
    run.save("scope-" + str(freq), record)
    cal = snap["calibration"]
    assert (
        snap["ready"] and len(snap["probe_mapping"]) == 8 and cal["mock_only"] is True
    )
    assert (cal["frequency_min_mhz"], cal["frequency_max_mhz"]) == (
        freq - 20,
        freq + 20,
    )
    button(dlg, "启动辐射测试").click()
    ident = record["execution_id"]
    expect(dlg.get_by_text(f"执行编号 {ident} · 服务端状态 执行完成")).to_be_visible(
        timeout=180000
    )
    with page.expect_response(
        lambda r: r.url.endswith("/" + ident + "/report")
    ) as viewed:
        button(dlg, "查看报告").click()
    report = page.get_by_role("dialog", name="测试报告", exact=True)
    expect(report.get_by_text("通过率未判定", exact=True)).to_be_visible()
    data = viewed.value.json()
    assert (
        data["execution_id"] == ident
        and data["overall_result"] == "undetermined"
        and data["pass_rate"] is None
    )
    assert (
        data["ota_setup"]["calibration"] == cal
        and data["ota_setup"]["probe_mapping"] == snap["probe_mapping"]
    )
    run.save("scope-report-" + str(freq), data)
    return ident
