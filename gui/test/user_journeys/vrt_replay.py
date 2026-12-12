"""由主控台打开执行历史；核对用户下载的两个归档入口。"""
import hashlib
import re

from playwright.sync_api import expect
from pypdf import PdfReader

from tasks import button, case_library, tab


def archive_copy(page, run, key, pdf, ident):
    pages = [p.extract_text().strip() for p in PdfReader(pdf).pages]
    assert len(pages) >= 2 and all(pages), [len(p) for p in pages]
    text = "\n".join(pages)
    assert "起点：" in text and "终点：" in text and "66.599999" not in text
    page.keyboard.press("Escape")
    tab(page, "数据归档与报告")
    tab(page, "我的报告")
    # 传导和空口可能同名，按执行编号定位，不依赖列表排序。
    row = page.get_by_role("row").filter(has_text=ident)
    expect(row).to_have_count(1)
    row.get_by_role("button").filter(has=page.locator("svg.tabler-icon-eye")).click()
    detail = page.get_by_role("dialog", name="报告详情")
    expect(detail.get_by_text("虚拟路测", exact=True)).to_be_visible()
    if key.startswith("twin-"):
        expect(detail).to_contain_text("已提前停止" if key == "twin-stop" else "到达路线终点")
        if key == "twin-stop":
            expect(detail.get_by_text("未触发", exact=True)).to_have_count(3)
    else:
        expect(detail.get_by_text("模拟播放位置（秒）", exact=True)).to_be_visible()
    run.capture(page, key + "-detail")
    page.keyboard.press("Escape")
    download = row.get_by_role("button").filter(has=page.locator("svg.tabler-icon-download"))
    download.hover()
    expect(page.get_by_text("下载报告", exact=True).first).to_be_visible()
    with page.expect_download() as copy:
        download.click()
    target = run.out / (key + "-from-list.pdf")
    copy.value.save_as(target)
    assert pdf.read_bytes() == target.read_bytes()
    run.save(key + "-pages", {"pages": pages, "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest()})
    return text


def history(page, run, mode):
    record = run.read(mode + "-report")
    ident = record["execution_id"]
    card = page.locator(f'[data-execution-id="{ident}"]')
    expect(card).to_contain_text("已完成")
    expect(card).to_contain_text("含模拟设备")
    button(card, "查看执行").click()
    dlg = page.get_by_role("dialog").filter(has_text=ident)
    expect(dlg.get_by_text("模拟播放位置（秒）", exact=True)).to_be_visible()
    expect(dlg).to_contain_text("不是设备回读")
    run.capture(page, mode + "-history")
    samples = record["observations"]
    assert any(s["metric"] == "playback_position_s" and s["value"] is not None
               and s["provenance"] == "simulated" for s in samples)
    assert all(s.get("device_playback_time_s") is None for s in samples)
    text = archive_copy(page, run, mode, run.out / (mode + "-archive.pdf"), ident)
    assert "模拟播放" in text and "设备时间未测" in text
    if mode == "ota":
        assert "假定恒速 5 m/s 推算" in text
    return ident


def twin(page, run, action):
    key = "twin-" + action
    case_library(page)
    tab(page, "虚拟路测")
    page.get_by_placeholder("搜索场景名称、描述或标签...").fill("Highway High Speed")
    button(page, "准备测试").first.click()
    button(page, "数字孪生（软件模拟）").click()
    dlg = page.get_by_role("dialog", name=re.compile("数字孪生.*Highway High Speed"))
    dlg.get_by_label("模拟回放倍率").fill("5" if action == "watch" else "1")
    with page.expect_response(lambda r: r.url.endswith("/road-test/executions")
                               and r.request.method == "POST") as saved:
        button(dlg, "启动数字孪生").click()
    assert saved.value.ok, saved.value.text()
    ident = saved.value.json()["execution_id"]
    expect(dlg).to_contain_text(f"执行记录 {ident} · 运行中")
    run.capture(page, key + "-started")
    if action == "leave":
        # 销毁当前页面的时钟和轮询，主控台只观察执行列表。
        page.reload(wait_until="domcontentloaded")
        tab(page, "主控台")
        card = page.locator(f'[data-execution-id="{ident}"]')
        expect(card).to_contain_text("软件仿真")
        expect(card).to_contain_text("已完成", timeout=105000)
        run.capture(page, key + "-dashboard")
        button(card, "查看执行").click()
    elif action == "stop":
        button(dlg, "停止数字孪生").click()
    expect(dlg).to_contain_text("播放已停止" if action == "stop" else "播放已结束，已到达路线终点", timeout=35000)
    expect(dlg).to_contain_text("报告已归档", timeout=30000)
    expect(dlg).to_contain_text(ident)
    run.capture(page, key + "-archived")
    link = dlg.get_by_role("link", name="下载模拟报告")
    with page.expect_download() as dl:
        link.click()
    pdf = run.out / (key + ".pdf")
    dl.value.save_as(pdf)
    text = archive_copy(page, run, key, pdf, ident)
    for second in (20, 40, 60):
        status = "未触发" if action == "stop" else "已触发"
        assert f"{second} 秒 · 人工编排 · {status}" in text
    assert "不计入切换成功率" in text
    return ident
