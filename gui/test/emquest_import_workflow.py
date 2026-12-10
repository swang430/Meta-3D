"""P1-107 第一组浏览器回归：EMQuest 输出校准导入、缺口定位、审核采用、冻结记录与换件失效。"""
from __future__ import annotations

import hashlib
from pathlib import Path

from playwright.sync_api import expect

REPO_ROOT = Path(__file__).resolve().parents[2]
REAL_SAMPLE_DIR = REPO_ROOT / "EMQ Range loss and Ripple Results/Range loss/MIMO OTA Cal DATA/20250410(5G n3)"


def _select_mantine(page, root, label: str, option_text: str):
    control = root.get_by_role("textbox", name=label)
    control.click()
    page.get_by_role("option").filter(has_text=option_text).first.click()


def verify_emquest_import(page, url: str):
    sample_v = REAL_SAMPLE_DIR / "16V 1842.5&1880.csv"
    sample_h = REAL_SAMPLE_DIR / "16H 1842.5&1880.csv"
    assert sample_v.exists() and sample_h.exists(), f"缺少本机只读真实样本：{REAL_SAMPLE_DIR}"
    sha_v = hashlib.sha256(sample_v.read_bytes()).hexdigest()
    sha_h = hashlib.sha256(sample_h.read_bytes()).hexdigest()

    # 切回 PC06A2入口甲 的「系统校准」工作台
    page.goto(url)
    _select_mantine(page, page, "当前 LabProfile", "PC06A2入口甲")
    page.get_by_role("tab", name="系统校准", exact=True).click()
    page.get_by_role("button", name="首次校准系统").click()
    _select_mantine(page, page, "本次采用的接线图", "显式路径甲")
    page.get_by_text("在已保存的接线图中匹配到 2 条通路。").wait_for()

    page.get_by_role("tab", name="采集与导入数据", exact=True).click()
    panel = page.get_by_test_id("emquest-import-panel")
    panel.locator("summary").click()

    # 1. 导入真实样本 16V 与 16H，核对 16 个垂直端口、16 个水平端口、2 个频点及各自 SHA-256 摘要
    file_input = panel.locator("input[type='file']")
    file_input.set_input_files(str(sample_v))
    panel.get_by_role("button", name="导入原件").click()
    expect(panel.get_by_text("16V 1842.5&1880.csv")).to_be_visible()
    expect(panel.get_by_text("16 端口 · 1842.5, 1880 MHz").first).to_be_visible()
    expect(panel.get_by_text(sha_v[:12])).to_be_visible()

    _select_mantine(page, panel, "文件类型", "输出校准 CSV（水平极化）")
    file_input.set_input_files(str(sample_h))
    panel.get_by_role("button", name="导入原件").click()
    expect(panel.get_by_text("16H 1842.5&1880.csv")).to_be_visible()
    expect(panel.get_by_text(sha_h[:12])).to_be_visible()

    # 重复导入同一原件应识别
    _select_mantine(page, panel, "文件类型", "输出校准 CSV（垂直极化）")
    file_input.set_input_files(str(sample_v))
    panel.get_by_role("button", name="导入原件").click()
    expect(panel.get_by_text("内容完全一致，已复用原件记录", exact=False)).to_be_visible()

    # 2. 仅映射垂直通路（故意留空水平通路）并提交审核有效
    _select_mantine(page, panel, "选择输出校准原件", "16V 1842.5&1880.csv")
    _select_mantine(page, panel, "目标物理通路", "fixed-v")
    _select_mantine(page, panel, "文件输出端口（Output Port）", "端口 1")
    _select_mantine(page, panel, "实测频点（MHz）", "1842.5 MHz")
    panel.get_by_label("已核对链路两端（起点物理输出口到参考天线输出接头）").check()
    panel.get_by_label("链路两端核对说明").fill("已核对 F64 Out 1 至参考天线输出接头")
    panel.get_by_label("已核对功放状态及工作点").check()
    panel.get_by_label("功放状态说明").fill("功放开启，状态一致")
    panel.get_by_label("参考天线型号与编号").fill("ETS 3126-1800 SN 00271041")
    panel.get_by_label("参考天线位置与极化朝向").fill("静区中心垂直极化")
    _select_mantine(page, panel, "环回线修正核对", "已核对：环回线损耗已正确扣除")
    panel.get_by_label("环回线修正依据").fill("已核对 Loopback cable.csv")
    panel.get_by_label("覆盖频点与有效性依据").fill("1842.5 MHz 现场核对有效")
    _select_mantine(page, panel, "参考面对齐（终点为参考天线输出接头）", "已直接对应参考天线输出接头")
    panel.get_by_label("参考面核查依据").fill("隔离回归示例：参考面已对齐")
    _select_mantine(page, panel, "外部增益补偿实际施加位置", "仅由本系统信道引擎施加一次")
    panel.get_by_label("已查明仪器、工程与软件未重复补偿同一段").check()
    panel.get_by_label("补偿位置查重依据").fill("F64 输出损耗为 0 dB，仅信道引擎施加一次")
    _select_mantine(page, panel, "提交核对结论", "提交审核有效")
    panel.get_by_role("button", name="保存本路核对记录").click()
    expect(panel.get_by_text("已保存为「审核有效」", exact=False)).to_be_visible()

    # 3. 缺口核对：1842.5 MHz 指出缺水平通路；2565 MHz 指出缺 2565 MHz 频点
    panel.get_by_role("button", name="核对缺口与补测清单").click()
    expect(panel.get_by_text("缺少端口映射", exact=True)).to_be_visible()
    expect(panel.get_by_text("fixed-h", exact=False).first).to_be_visible()

    panel.get_by_label("检查目标频点（MHz）").fill("2565")
    panel.get_by_role("button", name="核对缺口与补测清单").click()
    expect(panel.get_by_text("缺少目标频点", exact=True)).to_be_visible()
    expect(panel.get_by_text("2565 MHz", exact=False).first).to_be_visible()

    # 4. 在界面确认采用垂直通路，并补全水平通路审核采用
    panel.get_by_role("button", name="确认采用此 EMQuest 外部增益").click()
    expect(panel.get_by_text("已确认采用 EMQuest 外部增益", exact=False)).to_be_visible()

    _select_mantine(page, panel, "选择输出校准原件", "16H 1842.5&1880.csv")
    _select_mantine(page, panel, "目标物理通路", "fixed-h")
    _select_mantine(page, panel, "文件输出端口（Output Port）", "端口 17")
    _select_mantine(page, panel, "实测频点（MHz）", "1842.5 MHz")
    panel.get_by_role("button", name="保存本路核对记录").click()
    expect(panel.get_by_text("fixed-h（1842.5 MHz）已保存为「审核有效」", exact=False)).to_be_visible()
    panel.get_by_role("button", name="确认采用此 EMQuest 外部增益").click()
    expect(panel.get_by_text("已确认采用 EMQuest 外部增益（净损耗 26.2956 dB", exact=False)).to_be_visible()

    # 5. 在目标频点校准来源卡查询 1842.5 MHz，核对两路均为 EMQuest 历史导入
    page.get_by_role("tab", name="目标频点校准来源", exact=True).click()
    avail = page.get_by_test_id("route-availability")
    avail.get_by_label("目标频率（MHz）").fill("1842.5")
    avail.get_by_role("button", name="查询目标来源").click()
    expect(avail.get_by_text("目标链均有来源")).to_be_visible()
    expect(avail.get_by_text("EMQuest 历史导入")).to_have_count(2)
    expect(avail.get_by_text("24.6293")).to_be_visible()
    expect(avail.get_by_text("26.2956")).to_be_visible()
