"""操作员另存场景，在准备时修正工作点，再检查执行与原场景。"""
import re
from playwright.sync_api import expect
from vrt_cdl_workflow import select


def verify_scene_parameters(page, url):
    page.goto(url)
    page.get_by_text("测试管理", exact=True).first.click(timeout=60000)
    page.get_by_role("tab", name="虚拟路测").click()
    card = page.locator(".mantine-Card-root").filter(has_text="Highway High Speed")
    card.get_by_role("button", name="场景操作").click()
    page.get_by_role("menuitem", name="另存为自定义场景").click()
    editor = page.get_by_role("dialog", name="编辑道路场景")
    editor.get_by_role("textbox",name=re.compile("^场景名称")).fill("高速道路工作点回归")
    editor.get_by_label("频段", exact=True).fill("n41")
    editor.get_by_label("场景中心频率（MHz）").fill("2565")
    editor.get_by_label("终端协议说明（仅记录）").fill("模拟车载终端")
    with page.expect_response(lambda r: "/scenarios/highway-" in r.url and r.request.method == "PUT") as saved:
        editor.get_by_role("button", name="另存为自定义场景").click()
    assert saved.value.ok, saved.value.text()
    custom = saved.value.json()
    assert custom["id"] != "highway-high-speed-001" and custom["network"]["band"] == "n41"
    assert custom["events"] and len(custom["base_stations"]) == 4 and len(custom["route"]["waypoints"]) == 40
    assert custom["network"]["terminal_protocol"] == "模拟车载终端"

    scene = page.locator(".mantine-Card-root").filter(has_text="高速道路工作点回归")
    scene.get_by_role("button", name="准备测试", exact=True).click()
    page.get_by_role("button", name="辐射测试（模拟硬件）", exact=True).click()
    select(page, page, "测试信道", "浏览器 CDL-C")
    page.get_by_role("button", name="用此信道准备测试").click()
    ota = page.get_by_role("dialog", name="辐射测试准备与执行")
    ota.get_by_role("button", name="修改本次场景参数").click()
    trial = page.get_by_role("dialog", name="修改本次场景参数")
    expect(trial.get_by_label("频段", exact=True)).to_have_value("n41")
    trial.get_by_label("场景中心频率（MHz）").fill("3500")
    trial.get_by_role("button", name="应用到本次测试").click()
    expect(ota.get_by_text(re.compile("中心频率 3500 MHz 不在本次频段 n41"))).to_be_visible()
    ota.get_by_role("button", name="修改本次场景参数").click()
    trial.get_by_label("频段", exact=True).fill("n78")
    trial.get_by_role("button", name="应用到本次测试").click()
    expect(ota.get_by_text(re.compile("本次网络.*n78"))).to_be_visible()
    expect(ota.get_by_text(re.compile("中心频率 3500 MHz 不在本次频段"))).to_have_count(0)
    expect(ota.get_by_text("请选择已启用的实验室。", exact=False)).to_be_visible()
    page.keyboard.press("Escape")

    scene.get_by_role("button", name="准备测试", exact=True).click()
    page.get_by_role("button", name="传导测试", exact=True).click()
    select(page, page, "测试信道", re.compile("回归传导模拟清单"))
    page.get_by_role("button", name="用此信道准备测试").click()
    conducted = page.get_by_role("dialog", name="传导测试准备与执行")
    conducted.get_by_role("button", name="修改本次场景参数").click()
    trial.get_by_label("场景中心频率（MHz）").fill("3510")
    trial.get_by_role("button", name="应用到本次测试").click()
    expect(conducted.get_by_text(re.compile("3510 MHz 不在本次频段 n41"))).to_be_visible()
    conducted.get_by_role("button", name="清除本次场景修改").click()
    expect(conducted.get_by_text(re.compile("3510 MHz 不在本次频段 n41"))).to_have_count(0)
    page.keyboard.press("Escape")
    scene.get_by_role("button", name="准备测试", exact=True).click()
    page.get_by_role("button", name="数字孪生（软件模拟）", exact=True).click()
    twin = page.get_by_role("dialog", name=re.compile("数字孪生（模拟）"))
    twin.get_by_role("button", name="修改本次场景参数").click()
    expect(trial.get_by_label("频段", exact=True)).to_have_value("n41")
    expect(trial.get_by_label("场景中心频率（MHz）")).to_have_value("2565")
    trial.get_by_label("场景说明", exact=True).fill("仅限本次数字孪生")
    trial.get_by_role("button", name="应用到本次测试").click()
    with page.expect_response(lambda r: r.url.endswith("/road-test/executions") and r.request.method == "POST") as created:
        twin.get_by_role("button", name="启动数字孪生").click()
    assert created.value.ok, created.value.text()
    frozen = created.value.json()["config"]["digital_twin"]
    assert frozen["scenario_snapshot"]["description"] == "仅限本次数字孪生"
    assert frozen["scenario_snapshot"]["network"]["band"] == "n41"
    assert frozen["provenance"] == "simulated"
    twin.get_by_role("button", name="停止数字孪生").click()
    page.keyboard.press("Escape")
    scene.get_by_role("button", name="场景操作").click()
    page.get_by_role("menuitem", name="编辑", exact=True).click()
    expect(editor.get_by_label("场景说明")).to_have_value(custom["description"])
    expect(editor.get_by_label("频段", exact=True)).to_have_value("n41")
    editor.get_by_role("button", name="取消").click()
