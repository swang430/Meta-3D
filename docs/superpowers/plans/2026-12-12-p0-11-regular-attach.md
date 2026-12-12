# P0-11 常规 LTE 与 5G NR 共用接入检查 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 用例在模拟中也能发现接入后掉线、读数异常，而不是照常采样。
**Architecture:** 保留现有五阶段和驱动，复用 MeasureExecutor 的接入检查。按真实驱动身份分开处理“演练能否继续”和“是否真的接入”。不再维护模拟状态判断的测试副本。
**Tech Stack:** Python、pytest、模拟基站。
**Spec:** [共用测试流程](../specs/2026-12-12-shared-test-workflow-design.md)

## Global Constraints

仅全模拟隔离服务，不连现场。不改真机命令、参数、正式判定、数值模型、档案或日常服务。

## Review Focus

- 直通、启动衰落及最终态三个入口；失败不得采样，取消不转成功。
- 模拟连接不写已接入，不作为现场证据；失败执行仍进入清理。
- 复用现有用例、结果和报告路径，不建平行流程。

---

### Task 1: 生产执行器的接入后检查
**Files:** api-service/app/services/mimo_ota/executors/measure.py、api-service/tests/test_commissioning_e2e_p06.py、api-service/tests/test_attach_milestones.py
**Interfaces:** 沿用 get_cell_state 与原有接入记录。
- [ ] 在 api-service 的隔离库运行 `.venv/bin/python -m pytest -q tests/test_commissioning_e2e_p06.py -k simulated_link`，看到掉线后仍采样或不读取状态。
- [ ] 统一读取；模拟断开、超时停止，模拟通过保持真实证据未知；保留真机原处理。
- [ ] 复跑与核对接入里程碑，`git commit -m 'fix: 常规演练在接入后核对模拟连接状态'`。

### Task 2: 双制式和异常路径验证
**Files:** api-service/tests/test_commissioning_e2e_p06.py、api-service/app/services/mimo_ota/executors/measure.py、api-service/app/services/test_case_runner.py、api-service/app/api/test_execution.py、gui/src/components/TestPlanManagement/TestCaseLibrary.tsx、docs/roadmap-first-call.md
**Interfaces:** 验证共用阶段、清理、报告与限制。
- [ ] 验证常规 LTE、NR 演练，检查失败、取消与正常结束的差异，确保不写真实结论。
- [ ] 用例库直接执行发现：三方位各两窗时模拟 LTE 只执行三次，首窗取消仍采到底。让模拟也逐窗执行，方位和窗口开始前读取执行状态，取消记录不宣称设备已停。涉及共用执行路径，最终做后端全量。
- [ ] 核对同根测试，按范围运行相关门，记录边界，`git diff --check`。
- [ ] `git commit -m 'test: 核对常规测试模拟结果和中止路径'` 后独立审查、外审。
