# P0-12 高速道路传导共用播放与采样步骤 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 用同一份 LTE B41 2×2 设备工程演练时，小区已开不能当作终端已接入；中途停播不能留下完整下行窗口。
**Architecture:** 复用 conducted_runner 的活动任务、计时、停止与报告，沿用各自驱动的状态接口，不新增硬件命令。
**Tech Stack:** Python、pytest、现有浏览器用例。
**Spec:** [共用测试流程](../specs/2026-12-12-shared-test-workflow-design.md)

## Global Constraints

仅离线全模拟，原件不可用时另列离线样本结果，不伪造原件或现场结论。不改变真机接管、功率核对、部分完成或清理规则，不修改日常库和服务。

## Review Focus

- 校验终端接入和逐窗口播放状态，保持软件数据来源，播放截止后不写半窗。
- 独立复核停止、归档和原有 4×2 模拟清单、OTA 的兼容性。

---

### Task 1: 演练接入和播放检查
**Files:** api-service/tests/test_vrt_mock_smu.py、api-service/app/services/road_test/conducted_runner.py
**Interfaces:** 现有小区、播放状态和独立测量窗口。
- [ ] 在 api-service 运行 `.venv/bin/python -m pytest tests/test_vrt_mock_smu.py`，复现小区已开但未接入仍启动及窗口内停播仍保存。
- [ ] 修正状态来源，在演练开启小区前及每个窗口后确认播放，超时或拒绝不写窗口，原有清理仍执行。
- [ ] 复跑相同用例及真机替身的截止边界，提交 `git commit -m 'fix: 传导演练按接入和播放状态确认独立窗口'`。

### Task 2: 高速道路流程回归
**Files:** api-service/tests/test_vrt_mock_smu.py、docs/roadmap-first-call.md（原拟用的首跑脚本未纳入版本控制，使用当前界面手填 LTE 参数。）
**Interfaces:** 现有道路准备、执行、停止与归档。
- [ ] 通过可见 Chrome 验证高速道路预设与 2×2 传导工程，核对报告、摘要、模拟来源和独立窗口；无原件时标明证据限制。
- [ ] 复核影响范围，运行必要回归，`git diff --check`，提交验证结论，独立审查后外审。
