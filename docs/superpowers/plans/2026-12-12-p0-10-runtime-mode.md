# P0-10 仪器资源运行方式 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在仪器资源页区分默认方式、实际驱动和上次可用性检查。
**Architecture:** 只读获取当前服务实例，在同一请求内按类别判断，前端只汇总显示。启动依据仍在各业务后端。
**Tech Stack:** FastAPI、OpenAPI、React、Node test、pytest、Chrome
**Spec:** [设计](../specs/2026-12-12-shared-test-workflow-design.md)

## Global Constraints

仅隔离测试库与模拟驱动；不得接入仪器、改启动或历史、改变执行资格。禁止按模式或类名猜驱动。

## Review Focus

- 未初始化时读取不创建服务，重载时不发布肯定结论。
- 逐类使用现有注册表，未知与缺失分开。
- 读失败和变更后不沿用旧结论。
- 真实驱动不等于已连接，强制模拟不提供真机切换。
- 不增加连接、授权或参与设备条件。

---

### Task 1: 只读运行方式
**Files:** api-service/app/services/instrument_hal_service.py、api-service/app/api/instrument.py、api-service/tests/test_hal_runtime_status.py、api/openapi.yaml、gui/src/types/api.generated.ts
**Interfaces:** GET /api/v1/instruments/hal/status 保留 mode、driver_count、active_drivers，增加 runtime_state、driver_modes。
- [ ] 在隔离库从 api-service 执行 `.venv/bin/python -m pytest -q tests/test_hal_runtime_status.py`，确认 `assert data["driver_modes"]["baseStation"] == "real"` 等先失败。
- [ ] 增加只读 hal_runtime_status，用现有类别白名单判断 mock、real、unknown、unloaded；未就绪或重载不返回身份结论。更新契约，gui 执行 `npm run openapi:generate`。
- [ ] 重跑上述测试，成功后 `git commit -m "feat: 逐类读取当前服务实际加载的驱动"`。

### Task 2: 仪器资源显示
**Files:** gui/src/App.tsx、gui/src/halRuntimeStatus.ts、gui/test/halRuntimeStatus.test.ts
**Interfaces:** 用生成类型和原 readiness，不把初始化结果说成实时连接。
- [ ] `node --test gui/test/halRuntimeStatus.test.ts` 先观察缺少驱动分类功能，检查 `assert.equal(view.summary, '混合驱动')` 和读取失败、重载等状态。
- [ ] 实现 halRuntimeView；更新仪器资源卡、全局选择和逐类保存后的查询，成功失败均作废旧值。
- [ ] 重跑测试和 gui 下 `npm run build`，通过后 `git commit -m "feat: 分开展示默认方式、驱动身份与初始化检查"`。

### Task 3: 浏览器和交付
**Files:** gui/test/halRuntimeStatus.browser.js、docs/roadmap-first-call.md
**Interfaces:** 通过隔离全模拟服务检查实际页面；仅观察只读状态和界面操作。
- [ ] 在全模拟环境进入仪器资源，核查默认、实际类别与可用情况，记录异常和修复；不切真实模式。
- [ ] 运行关联回归和共享接口后端全量，记录结果、未验边界，执行 `git diff --check`。
- [ ] `git commit -m "test: 核对模拟服务的仪器资源界面"` 后独立审查整片并外审。
