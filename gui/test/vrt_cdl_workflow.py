"""从场景测试库选择信道，按操作员看到的提示修正条件并归档模拟测试。"""
import re

from playwright.sync_api import expect
from pypdf import PdfReader


def select(page, scope, label, option):
    scope.get_by_role("textbox", name=label, exact=True).click()
    page.get_by_role("option", name=option).click()


def prepare(page, scene):
    select(page, page, "本次测试场景", scene)
    page.get_by_role("button", name="用此信道准备测试").click()
    dialog = page.get_by_role("dialog", name="辐射测试准备与执行")
    scene_name = scene.split(" · ")[0]
    expect(dialog.get_by_text(scene_name + " · 下行 OTA", exact=True)).to_be_visible()
    select(page, dialog, "实验室", "OTA模拟实验室")
    select(page, dialog, "暗室", "模拟暗室")
    dialog.get_by_label("调整本次网络、终端、业务和指标").check()
    dialog.get_by_label("中心频率（MHz）", exact=True).fill("3500")
    dialog.get_by_label("本次带宽（MHz）").fill("40")
    dialog.get_by_label("终端协议配置（仅记录）").fill("车载终端模拟")
    select(page, dialog, "标准 CDL 发射基站", "Base Station 1 · 4T4R")
    return dialog


def register(dialog, name, high):
    panel = dialog.locator("details").filter(has_text="登记这套接线的模拟校准范围")
    panel.locator("summary").click()
    for label, value in [
        ("模拟校准名称", name), ("最低频率（MHz）", "3400"), ("最高频率（MHz）", high),
        ("支持带宽（MHz）", "100"), ("测试区直径（米）", "2"),
        ("模拟校准有效至（本地时间）", "2099-03-01T15:00"),
    ]:
        panel.get_by_label(label).fill(value)
    panel.get_by_role("button", name="保存模拟校准").click()
    expect(dialog.get_by_label("本次使用的模拟校准")).to_have_value(re.compile(name))


def verify_scene_card_preparation(page, url):
    page.goto(url)
    page.get_by_text("测试管理", exact=True).first.click(timeout=60000)
    page.get_by_role("tab", name="虚拟路测").click()
    page.get_by_role("button", name="选择测试信道", exact=True).click()
    select(page, page, "测试信道", "回归未扫描的传导工程")
    card = page.locator(".mantine-Card-root").filter(has_text="Highway High Speed")

    def choose_mode(label):
        card.get_by_role("button", name="准备测试", exact=True).click()
        page.get_by_role("dialog", name="Highway High Speed · 选择测试方式").get_by_role(
            "button", name=label, exact=True
        ).click()

    choose_mode("传导测试")
    preparation = page.get_by_role("region", name="测试信道准备")
    expect(preparation).to_be_focused()
    expect(preparation.get_by_text("Highway High Speed · 传导测试准备", exact=True)).to_be_in_viewport()
    expect(page.get_by_role("textbox", name="本次测试场景")).to_have_value(re.compile("Highway High Speed"))
    expect(page.get_by_text("已登记设备路径，尚缺", exact=False)).to_be_visible()
    expect(page.get_by_role("button", name="用此信道准备测试")).to_have_count(0)
    print("Chrome 已重现：选传导后保留未扫描的设备工程，提示文件未核验，无法用此工程进入准备。", flush=True)
    page.get_by_role("button", name="改选可准备的传导信道").click(timeout=5000)
    expect(page.get_by_role("option", name="回归未扫描的传导工程")).to_have_count(0)
    page.get_by_role("option", name=re.compile("回归传导模拟清单")).click()
    page.get_by_role("button", name="用此信道准备测试").click()
    conducted = page.get_by_role("dialog", name="传导测试准备与执行")
    expect(conducted).to_be_visible()
    page.keyboard.press("Escape")
    choose_mode("辐射测试（模拟硬件）")
    expect(page.get_by_role("textbox", name="本次测试场景")).to_have_value(re.compile("Highway High Speed"))
    expect(page.get_by_role("textbox", name="测试信道", exact=True)).to_have_value("")
    page.get_by_role("button", name="选择可准备的OTA信道").click()
    page.get_by_role("option", name="浏览器 CDL-C").click()
    page.get_by_role("button", name="用此信道准备测试").click()
    expect(page.get_by_role("dialog", name="辐射测试准备与执行")).to_be_visible()
    page.keyboard.press("Escape")
    choose_mode("数字孪生（软件模拟）")
    expect(page.get_by_role("dialog", name=re.compile("数字孪生.*Highway High Speed")).get_by_role(
        "button", name="启动数字孪生"
    )).to_be_visible()


def verify_cdl_workflow(page, url):
    verify_scene_card_preparation(page, url)
    page.goto(url)
    page.get_by_text("测试管理", exact=True).first.click(timeout=60000)
    page.get_by_role("tab", name="虚拟路测").click()
    page.get_by_role("button", name="选择测试信道", exact=True).click()
    page.locator("label").get_by_text("OTA", exact=True).click()
    select(page, page, "测试信道", "浏览器 CDL-C")
    dialog = prepare(page, "校准复用道路 · 自定义场景")

    missing_radius = dialog.get_by_text("输出口 3 的探头 #3 缺少", exact=False)
    missing_wire = dialog.get_by_text("缺少输出口 8", exact=False)
    expect(missing_radius).to_be_visible()
    expect(missing_wire).to_be_visible()
    expect(dialog.get_by_role("button", name="启动辐射测试")).to_be_disabled()
    dialog.get_by_text("核对或修改暗室探头接线", exact=True).click()
    select(page, dialog, "修改所选暗室的探头", "#3 · V · 输出口 3")
    dialog.get_by_label("半径（米）").fill("4")
    dialog.get_by_role("button", name="保存并启用此暗室接线").click()
    expect(missing_radius).to_have_count(0)
    select(page, dialog, "修改所选暗室的探头", "#8 · V · 输出口 8")
    dialog.get_by_role("button", name="保存并启用此暗室接线").click()
    expect(missing_wire).to_have_count(0)
    expect(dialog.get_by_text("3480–3490 MHz", exact=False)).to_contain_text("3510–3520 MHz")
    register(dialog, "校准一", "3600")
    ready = dialog.get_by_text("可以生成标准 CDL 波形", exact=False)
    expect(ready).to_be_visible()

    dialog.get_by_role("button", name="更换测试信道").click()
    dialog = prepare(page, "3GPP UMa Handover · 标准场景")
    expect(dialog.get_by_label("本次使用的模拟校准")).to_have_value(re.compile("校准一"))
    expect(ready).to_be_visible()
    register(dialog, "校准二", "3700")
    dialog.get_by_role("button", name="更换测试信道").click()
    dialog = prepare(page, "校准复用道路 · 自定义场景")
    expect(dialog.get_by_text("有多条适用的模拟校准", exact=False)).to_be_visible()
    expect(ready).to_have_count(0)
    select(page, dialog, "本次使用的模拟校准", "校准二")
    expect(ready).to_be_visible()
    dialog.get_by_role("button", name="保存准备记录").click()
    expect(dialog.get_by_text("校准范围（仅模拟）", exact=False)).to_contain_text("3700 MHz")
    expect(dialog.get_by_text(re.compile(r"\.asc · [0-9a-f]{64}$"))).to_have_count(32)
    dialog.get_by_role("button", name="启动辐射测试").click()
    expect(dialog.get_by_text(re.compile(r"执行编号 .+ · 服务端状态 执行完成"))).to_be_visible(timeout=60000)
    expect(dialog.get_by_text("校准复用道路 · 下行 OTA", exact=True)).to_be_visible()
    dialog.get_by_role("button", name="查看报告").click()
    report = page.get_by_role("dialog", name="测试报告", exact=True)
    expect(report.locator(".mantine-Badge-root").get_by_text("未判定", exact=True)).to_be_visible()
    expect(report.get_by_text("通过率未判定", exact=True)).to_be_visible()
    page.keyboard.press("Escape")
    dialog.get_by_role("button", name="归档报告").click()
    expect(dialog.get_by_text(re.compile(r"归档报告编号 .+"))).to_be_visible()
    with page.expect_download() as download:
        dialog.get_by_role("link", name="下载归档报告").click()
    cover = PdfReader(download.value.path()).pages[0].extract_text()
    assert "校准复用道路" in cover and "未判定" in cover, "下载的报告未保留本次场景名和模拟判定"
