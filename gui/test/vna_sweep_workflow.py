"""在没有仪器绑定的隔离实验室，通过真实界面上传并回读模拟曲线。"""
import sqlite3
from pathlib import Path
from uuid import uuid4, UUID

from playwright.sync_api import expect


def verify_sweeps(page, fixture_database):
    def select(label, text):
        page.get_by_role("textbox", name=label, exact=True).click()
        page.get_by_role("option").filter(has_text=text).click()
    select("当前 LabProfile", "PC06A2入口乙")
    page.get_by_role("button", name="首次校准系统").click()
    select("本次采用的接线图", "显式路径乙")
    page.get_by_role("tab", name="采集与导入数据", exact=True).click()
    page.get_by_text("网分（VNA）扫频", exact=True).click()
    page.get_by_text("网络分析仪扫频：直接采集或导入（无需 F64）", exact=True).click()
    select("本次测量的物理接线", "fixed-v")
    select("原始数据来源", "模拟演练")
    page.get_by_label("网络分析仪型号与设备编号").fill("软件回归用仪器")
    page.get_by_label("原始测量时间（本地时间）").fill("2026-12-01T10:00")
    upload = page.locator('input[type=file]').last
    def save(name, raw):
        upload.set_input_files({"name": name, "mimeType": "text/plain", "buffer": raw})
        with page.expect_response(lambda r: r.request.method == "POST" and "/vna-sweeps?" in r.url) as saved:
            page.get_by_role("button", name="保存原始记录，待审阅").click()
        assert saved.value.ok, saved.value.text()
        return saved.value.json()["id"]
    raw = b"frequency_hz,s21_db\n3549990000,-3\n3550000000,-3.1"
    first = save("no-phase.csv", raw)
    page.get_by_text("模拟演练 · 待审阅 · 本记录不进入正式判定").wait_for()
    page.get_by_text("缺少测量参考阻抗", exact=False).wait_for()
    page.get_by_text("其中 0 点有相位", exact=False).wait_for()
    with page.expect_download() as dl:
        page.get_by_role("link", name="下载原始文件").click()
    assert Path(dl.value.path()).read_bytes() == raw
    page.get_by_label("要核对的实际频点（Hz）").fill("1000000000")
    page.get_by_role("button", name="核对该频点").click()
    page.get_by_text("此记录没有该频点的实测值。").wait_for()
    select("本次核对的用途", "两端接头间的传输相位")
    page.get_by_label("要核对的实际频点（Hz）").fill("3549990000")
    page.get_by_role("button", name="核对该频点").click()
    page.get_by_text("目标频点缺少相位", exact=False).wait_for()
    select("本次核对的用途", "测试区场强")
    page.get_by_text("两个接头之间的传输记录无法确认测试区场强", exact=False).wait_for()
    page.get_by_label("两端的校准参考面和转接件").fill("两个接头处")
    page.get_by_label("仪器校准状态和参考记录").fill("模拟直通参考 A")
    page.get_by_label("测量已扣除的引线或补偿").fill("模拟直通时扣除测试引线")
    def sweep(points, gain, phase):
        rows = [f"{1000+i} -40 0 {gain} {phase} -2 70 -40 0" for i in range(points)]
        return ("# MHz S DB R 50\n" + "\n".join(rows)).encode()
    second = save("before.s2p", sweep(21, -3, 90))
    third = save("after.s2p", sweep(22, -2, 100))
    assert len({first, second, third}) == 3
    select("选择要对照的另一份扫频", "no-phase.csv")
    page.get_by_text("两次测量的参考面缺失或不一致", exact=False).wait_for()
    select("选择要对照的另一份扫频", "before.s2p")
    expect(page.get_by_text("1000000000 Hz · 幅度变化 1 dB · 相位变化 10 °", exact=True)).to_be_visible()
    page.get_by_label("要核对的实际频点（Hz）").fill("1020000000")
    page.get_by_role("button", name="核对该频点").click()
    expect(page.get_by_text("1020000000 Hz · 幅度变化 1 dB · 相位变化 10 °", exact=True)).to_be_visible()
    page.get_by_label("要核对的实际频点（Hz）").fill("1021000000")
    page.get_by_role("button", name="核对该频点").click()
    page.get_by_text("两份记录在该频点没有共同实测值。").wait_for()

    page.get_by_label("要核对的实际频点（Hz）").fill("1e_9")
    page.get_by_role("button", name="核对该频点").click()
    expect(page.get_by_text("请输入大于零的有效频率，单位为 Hz。")).to_be_visible()
    expect(page.get_by_role("button", name="返回频点概览")).to_be_visible()
    # 这个小数在浏览器双精度下会落到已有频点，逐点回读与比较均应返回未测。
    page.get_by_label("要核对的实际频点（Hz）").fill("1020000000.00000005")
    page.get_by_role("button", name="核对该频点").click()
    expect(page.get_by_text("此记录没有该频点的实测值。")).to_be_visible()
    expect(page.get_by_text("两份记录在该频点没有共同实测值。")).to_be_visible()
    page.get_by_label("要核对的实际频点（Hz）").fill("1.020e9")
    page.get_by_role("button", name="核对该频点").click()
    expect(page.get_by_text("1020000000 Hz · 幅度变化 1 dB · 相位变化 10 °")).to_be_visible()

    # 隔离库中模拟旧版记录。重导同一文件要沿用原编号，列表与逐点回读按原件取频点。
    legacy = uuid4()
    with sqlite3.connect(fixture_database) as db:
        result = db.execute("UPDATE vna_sweep_imports SET id=?, details=json_set(details, "
                            "'$.start_hz', 1000000000.0000001, '$.end_hz', 1020000000.0000001) WHERE id=?",
                            (legacy.hex, UUID(second).hex))
        assert result.rowcount == 1
    assert save("before.s2p", sweep(21, -3, 90)) == str(legacy)
    expect(page.get_by_text("1000000000 至 1020000000 Hz", exact=False)).to_be_visible()
    with sqlite3.connect(fixture_database) as db:
        assert db.execute("SELECT count(*) FROM vna_sweep_imports").fetchone()[0] == 3


def verify_direct_capture(page):
    page.get_by_role("tab", name="采集与导入数据", exact=True).click()
    page.get_by_text("网分（VNA）扫频", exact=True).click()
    panel = page.locator("details").filter(has=page.get_by_text("网络分析仪扫频：直接采集或导入（无需 F64）", exact=True)).last
    if not panel.locator("summary").first.evaluate("node => node.parentElement.open"):
        panel.locator("summary").first.click()
    combo = panel.get_by_role("textbox", name="本次测量的物理接线", exact=True)
    if "fixed-v" not in combo.input_value():
        combo.click()
        page.get_by_role("option").filter(has_text="fixed-v").click()
    panel.get_by_text("从网络分析仪直接采集",exact=True).click()
    panel.get_by_label("本次采集的校准参考面和转接件").fill("演练 · 无源线两端")
    panel.get_by_label("本次仪器校准依据").fill("模拟双端口参考")
    panel.get_by_label("本次已扣除的补偿",exact=False).fill("无")
    panel.get_by_role("checkbox",name="已确认所选测段",exact=False).check()
    mode = panel.get_by_role("textbox", name="本次采集方式")
    mode.click()
    page.get_by_role("option", name="已登记的 ZNA 实机").click()
    panel.get_by_role("checkbox",name="已确认所选测段",exact=False).check()
    panel.get_by_role("button",name="开始直接采集").click()
    expect(panel.get_by_text("选择的采集方式与实际加载的网络分析仪不一致")).to_be_visible()
    mode.click()
    page.get_by_role("option", name="模拟演练",exact=True).click()
    panel.get_by_role("checkbox",name="已确认所选测段",exact=False).check()
    panel.get_by_role("button",name="开始直接采集").click()
    panel.get_by_role("button",name="取消采集并等待停发").click()
    expect(panel.get_by_text("已取消",exact=False).last).to_be_visible()
    with page.expect_response(lambda r: r.request.method=="POST" and r.url.endswith("/vna-captures")) as started:
        panel.get_by_role("button",name="开始直接采集").click()
    assert started.value.status==202, started.value.text()
    panel.get_by_role("button",name="查看本次逐频原件").click(timeout=15000)
    expect(panel.get_by_text("模拟演练 · 待审阅 · 本记录不进入正式判定")).to_be_visible()
    expect(panel.get_by_text("其中 3 点有相位",exact=False)).to_be_visible()
    with page.expect_download() as dl:
        panel.get_by_role("link",name="下载原始文件").click()
    import json
    assert json.loads(Path(dl.value.path()).read_bytes())["s21_sdata_reply"] == "0.5,0,0,0.5,-0.5,0"
