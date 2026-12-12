# 虚拟路测界面回归修复实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**目标：** 七项修复在同一 PR 交付，主控台、执行、回看与报告能核对到同一条记录。
**架构：** 复用服务端执行快照、模拟时钟和现有归档；显示依据与实测位置分开。主控台汇总入口不改变既有普通用例列表。
**技术：** Python、FastAPI、SQLAlchemy、ReportLab、React、Chrome。
**设计：** [已批准设计](../specs/2026-12-12-vrt-gui-regression-design.md)

## Global Constraints

只用新 SQLite 和模拟驱动；不接现场、不修改历史数据、不改随机吞吐或孪生模型，不把软件推算当实测。中文界面。每项先跑失败用例，修复后原命令须通过，按范围提交。

## Review Focus

- 旧计时器不能结束重新恢复的执行。
- 无对应关系时不写设备时间或路段。
- 起点坐标等于零应可见。
- 一类历史读取失败不得抹去另一类。
- 页面刷新后不得再次读取旧响应。

### Task 1: P2-150 回归入口

- [x] 以基线五处旧响应失败为反例；核对 gui/test/user_journeys/tasks.py 在刷新前已经取得保存结果。
- [x] 复用首次响应的 id，保留重开断言，提交；任务 6 复跑原四组，五次均须能继续。

### Task 2: P2-144 数字孪生收尾

- [x] api-service/tests/test_vrt_twin_finish.py：验证自然完成一次、暂停恢复、旧任务失效、中断、归档失败和重试。运行 python -m pytest -q tests/test_vrt_twin_finish.py，先观察不自动完成。
- [x] api/road_test.py 在启动和恢复后调度，到期按执行编号、运行区间和状态提交；复用 vrt_execution_service.py、twin_playback.py 和现有自动归档。main.py 处理可确认的中断，DigitalTwinExecutionModal.tsx 显示播放与归档状态。复跑并提交。

### Task 3: P2-145、149 模拟位置和显示

- [x] api-service/tests/test_vrt_mock_progress.py 验证新模拟样本播放时间与采样批次一致、设备时间为空；gui/test 下验证 formatVrtNumber(66.59999999999859) 为 66.6，零与未知有别。先跑对应 pytest 和 node --test。
- [x] conducted_runner.py 只在模拟分支记录模拟位置；ExecutionObservations.tsx、SimulationTimeline.tsx 等以相同来源显示。复跑并提交。

### Task 4: P2-146、147、149 报告

- [x] tests/test_vrt_report_consistency.py 检查 20/40/60 秒注记、提前停止、零坐标、封面单分页、5 m/s 恒速依据及缺测。python -m pytest -q tests/test_vrt_report_consistency.py 先红后绿。
- [x] 复用 api/mpdb_projects.py 已有的版本核对，在 road_project.py 的 project_playback 从原包读取并冻结时间依据，pdf_generator.py 从执行数据渲染，检查共享模板和数字精度，提交。

### Task 5: P2-148 最近执行

- [x] 在主控台相关测试覆盖两类混排、未启动、来源故障和按编号定位，先复现虚拟执行遗漏。
- [x] ZoneActiveRun.tsx 和历史入口使用最近五条摘要，体现失败来源和模式；服务端先排序再限量。复跑相关测试并提交。

### Task 6: 集成和交付

- [x] 在 gui/test/user_journeys 增加界面验收，重跑原四组以及孪生离页、停止、主控台与下载 PDF 核对。
- [x] 稳定输入后执行 api-service 的 python -m pytest、gui 的 npm run build，独立整片审查，补正后按影响面复验。
- [x] 核证后更新 docs/roadmap-first-call.md、单一 PR 的验证证据；最新提交的外审记录在 PR 中持续更新。
