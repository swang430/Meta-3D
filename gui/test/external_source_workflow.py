"""P1-108 外部信号源半自动校准浏览器回归（模拟驱动全流程 + 异常门禁验收）。"""
from __future__ import annotations

from playwright.sync_api import expect


def _select_mantine(page, root, label: str, option_text: str):
    control = root.get_by_role("textbox", name=label)
    control.click()
    page.get_by_role("option").filter(has_text=option_text).first.click()


def verify_external_source_calibration(page, url: str):
    page.goto(url)
    _select_mantine(page, page, "当前 LabProfile", "PC06A2入口甲")
    page.get_by_role("tab", name="系统校准", exact=True).click()
    page.get_by_role("button", name="首次校准系统").click()
    _select_mantine(page, page, "本次采用的接线图", "显式路径甲")
    page.get_by_text("在已保存的接线图中匹配到 2 条通路。").wait_for()

    page.get_by_role("tab", name="采集与导入数据", exact=True).click()
    page.get_by_text("外接信号源实测", exact=True).click()
    panel = page.get_by_test_id("external-source-calibration-panel")
    panel.locator("summary").click()

    # 1. 不选通路直接创建 → 提示缺少目标物理通路
    panel.get_by_role("button", name="生成接法指引并开始任务（模拟演练）").click()
    expect(panel.get_by_text("请先选择待补测的目标物理通路")).to_be_visible()

    # 2. 选择待补路径 fixed-v，生成参考与被测两种接法及换线前停发清单
    _select_mantine(page, panel, "待补测物理通路", "fixed-v")
    panel.get_by_role("button", name="生成接法指引并开始任务（模拟演练）").click()
    session_card = panel.get_by_test_id("external-source-active-session")
    expect(session_card.get_by_text("【参考测量接法】", exact=False)).to_be_visible()
    expect(session_card.get_by_text("【被测通路接法】", exact=False)).to_be_visible()
    expect(session_card.get_by_text("每次换线前应停止的输出", exact=False)).to_be_visible()

    # 3. 缺参考读数直接测被测通路 → 明确报缺少目标频点注入点参考读数
    session_card.get_by_label("已确认停发并按图改接外部信号源至被测通路注入接头").check()
    session_card.get_by_role("button", name="执行被测通路测量并计算").click()
    expect(session_card.get_by_text("缺少目标频点", exact=False)).to_be_visible()

    # 4. 仪器被占用演练 → 409 提示
    _select_mantine(page, session_card, "离线演练工况（模拟驱动）", "演练：仪器被占用")
    session_card.get_by_role("button", name="执行参考测量（记录注入点实际功率）").click()
    expect(session_card.get_by_text("占用", exact=False)).to_be_visible()

    # 5. 停发无法确认演练 → cleanup_unconfirmed，绝不显示可改接提示！
    _select_mantine(page, session_card, "离线演练工况（模拟驱动）", "演练：停发无法确认")
    session_card.get_by_role("button", name="执行参考测量（记录注入点实际功率）").click()
    expect(session_card.get_by_test_id("rewire-blocked-alert")).to_be_visible()
    expect(session_card.get_by_test_id("safe-rewire-prompt")).to_have_count(0)
    expect(session_card.get_by_text("输出停发未确认", exact=False)).to_be_visible()

    # 6. 取消演练 → 核对真实清理状态（输出停发已确认、控制权已归还）
    _select_mantine(page, session_card, "离线演练工况（模拟驱动）", "演练：采集中途取消并清理")
    session_card.get_by_role("button", name="执行参考测量（记录注入点实际功率）").click()
    expect(session_card.get_by_text("已取消并清理")).to_be_visible()
    expect(session_card.get_by_text("输出停发已确认 · 仪器控制权已归还", exact=False)).to_be_visible()

    # 7. 正常走完：参考测量 → 确认停发 → 提示可改接 → 改接 → 被测通路测量 → 审阅与返回
    _select_mantine(page, session_card, "离线演练工况（模拟驱动）", "正常采集并确认停发")
    session_card.get_by_role("button", name="执行参考测量（记录注入点实际功率）").click()
    expect(session_card.get_by_test_id("safe-rewire-prompt")).to_be_visible()
    session_card.get_by_label("已确认停发并按图改接外部信号源至被测通路注入接头").check()
    session_card.get_by_role("button", name="执行被测通路测量并计算").click()
    expect(session_card.get_by_text("采集完成（模拟演练）")).to_be_visible()
    expect(session_card.get_by_text("24.589967", exact=False).first).to_be_visible()

    # 返回任务准备并确认历史列表可见
    panel.get_by_role("button", name="返回任务准备").click()
    expect(panel.get_by_text("本接线图近期外部信号源校准任务")).to_be_visible()
