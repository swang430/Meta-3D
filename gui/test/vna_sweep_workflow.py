"""在没有仪器绑定的隔离实验室，通过真实界面上传并回读模拟曲线。"""
from pathlib import Path

from playwright.sync_api import expect


def verify_sweeps(page):
    def select(label, text):
        page.get_by_role("textbox", name=label, exact=True).click()
        page.get_by_role("option").filter(has_text=text).click()
    select("当前 LabProfile", "PC06A2入口乙")
    page.get_by_role("button", name="首次校准系统").click()
    select("本次采用的接线图", "显式路径乙")
    page.get_by_text("导入网络分析仪扫频记录（无需 F64）", exact=True).click()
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
    second = save("before.s2p", b"# MHz S DB R 50\n3549.99 -40 0 -3 90 -2 70 -40 0")
    third = save("after.s2p", b"# MHz S DB R 50\n3549.99 -40 0 -2 100 -2 70 -40 0")
    assert len({first, second, third}) == 3
    select("选择要对照的另一份扫频", "no-phase.csv")
    page.get_by_text("两次测量的参考面缺失或不一致", exact=False).wait_for()
    select("选择要对照的另一份扫频", "before.s2p")
    expect(page.get_by_text("幅度变化 1 dB · 相位变化 10 °", exact=False)).to_be_visible()
