# 模拟校准闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 从日常实验室的模拟运行入口完成批采集、传导端口演练与报告查询。

**Architecture:** 保留原校准批及其子证据；缩小进度读取和重绘范围。传导使用原准备解析器和独立的演练存储，报告根据已保存的证据生成。

**Tech Stack:** FastAPI、SQLAlchemy、Pydantic、React、Mantine、React Query、现有 PDF 生成设施。

**Spec:** [批准的设计](../specs/2026-12-12-calibration-mock-workflow-design.md)

## Global Constraints

- 一个 PR；全模拟，禁止设备 I/O、改原图、写正式校准或触发日常服务重载。
- 后端测试从 api-service 执行，用新临时 SQLite、全模拟环境启动；前端从 gui 执行。接口同步 api/openapi.yaml、相应 TypeScript 类型与调用。不可通过改旧断言掩盖失败。
- 模拟不是实测，缺损不补零，历史不可改写。模拟不影响功率、正式判定与证书。

## Review Focus

1. 启动超时后重试不产生第二批。
2. 取消或步骤变更不继续，终态凭据不全不解锁。
3. 旁路仪器停用与参与驱动缺失要区别处理。
4. 重排、复用及更换线缆后不重复计量、不沿用旧引用。
5. 跨实验室请求和缺损旧记录不能拿到完整报告。

**实施约定：** 在原有批次幂等请求和历史恢复基础上，新增只读按键状态查询，区分核验中、已落库和未知，后者不释放。按键核对实验室和请求，预检拒绝不留运行批；旧请求缺 auto_virtual_steps 等同 false，不改写旧行。传导记录使用新增独立表和 Alembic 迁移，数据库约束同一实验室同一幂等键唯一；原始输入、结果与范围摘要随记录冻结。GUI 的导出验收须重开页面、核对终态软件锁及实测表计数。完整模型按单频正验，模型缺项在多频反验。

### Task 1：P2-151 批量控制与增量显示

**Files:** api-service/app/{api/route_batch.py,schemas/route_batch.py,services/calibration/{route_batch_jobs,route_batch_plan,configuration_scope,fixed_route_jobs}.py}；gui/src/{api/labProfileService.ts,features/TopologyEditor/{RouteBatchPanel.tsx,routeCalibrationState.ts}}。
**Interfaces:** BatchPlanRequest 增加严格布尔 auto_virtual_steps=false。新增 GET 原批次地址下 /progress，按批号返回状态、当前项、步骤、轻量条目及最终提交字段；保留原完整 GET 和原启动协议。按实验室、幂等键与原始请求恢复。
- [ ] 增加 tests/test_mock_batch_workflow.py：test_same_request_one_batch 断言两次同键同体只一父批；test_virtual_steps 断言无开关、相同位置、明确全模拟时自动完成，开关、绑定漂移、清理不明或取消不自动续；test_inactive_unrelated 仅非参与资源停用可演练，正式范围不变。
- [ ] 在 test/pc06a1Batch.test.ts 增加检测：assert.deepEqual(changedChildIds(before, after), ['only-new'])；assert.equal(batchPureSimulationEnded(incomplete, []), false)。检查损坏子记录和最终重读。
- [ ] 运行 python -m pytest tests/test_mock_batch_workflow.py -q 和 node --experimental-strip-types --test test/pc06a1Batch.test.ts，确认新用例先失败。
- [ ] 实现以上契约；预览与启动重核共用范围。同一项请求不能因超时重新分配键。界面立即显示“正在提交，正在核实是否已受理”，通过幂等查询找回原批；压缩重复解析，保留每次操作前重验。对完整模型按通路频率列出缺项，下载样本模板。
- [ ] 实现 changedChildIds(before: BatchJobRecord | undefined, after: BatchJobRecord): string[]，复用同批已核记录，最终回读全部；不在每次变化时刷新历史列表。旧的人工确认和安全结束条件不放宽。
- [ ] 重跑上述测试及 python -m pytest tests/test_pc06a1_batch_api.py tests/test_pc06a1_batch_jobs.py tests/test_pc04a14_status_read_race.py -q，应全部通过。提交 feat(P2-151): 批量模拟校准及恢复。

### Task 2：P2-152 设备工程传导端口演练

**Files:** 修改 api-service/app/api/road_test_conducted.py、services/pdf_generator.py；新增 app/services/road_test/conducted_rehearsal.py；修改 gui/src/components/VirtualRoadTest/{ConductedExecutionModal,ConductedSetup,ConductedCalibration}.tsx、gui/src/{api/roadTestService,types/roadTest}.ts。
**Interfaces:** Selection.simulated_calibration_id: UUID | None；在传导路由下新增 POST /rehearsals/preview 与 /rehearsals，传入 selection、按线缆的演练值，保存另需预览摘要和幂等键。load_rehearsal(db, lab_id: UUID, record_id: UUID) -> dict 只读本实验室独立演练证据；不得使用正式校准 ID。
- [ ] tests/test_conducted_rehearsal.py 新增 test_four_cables：assert len(rows)==4；assert rows[0]["samples_dbm"]==pytest.approx([-3.1,-3.05,-3,-2.95,-2.9])。test_missing_and_stale 覆盖缺损、换线和跨库；test_replay_and_real 拒绝伪造及真实引用，重发只保存一份。
- [ ] 运行 python -m pytest tests/test_conducted_rehearsal.py -q 核对缺接口导致失败。
- [ ] 在 resolve 的已验证模拟设备工程路径提取物理线缆，按设计公式计算；预览无写入，保存使用独立记录、明确来源与版本，不改播放清单分支；重核与冻结引用，归档及 PDF 保留标记、编号与摘要。
- [ ] 从现有传导准备打开演练，引用可选，取消不保存。区分登记已有实测报告与新建演练；系统校准传导工作台解释入口。
- [ ] 重跑测试和 python -m pytest -k 'conducted or port_calibration' -q，应无新增失败；提交 feat(P2-152): 模拟端口演练。

### Task 3：P2-153 归档、导出、整体验收

**Files:** 新增 api-service/app/{api/calibration_rehearsals,services/calibration/rehearsal_reports}.py，在 app/main.py 注册；gui/src/components/SystemCalibration/{index,CertificateViewer,RehearsalReports}.tsx，复用现有模拟结果及 CSV 规则。
**Interfaces:** GET /lab-profiles/{lab_id}/calibration-rehearsals 分页；/{kind}/{id} 详情及其 /pdf、/csv；kind 为 batch 或 conducted，复用任务二详情、原始批最终凭据与只读子结果。
- [ ] tests/test_calibration_rehearsals.py 中 test_scope_and_partial 断言异库 404、缺损不可完整导出；test_report 断言 PDF 每页有“模拟演练，非实测，不是校准证书”、CSV 每行均无正式资格、正式表数量不变、分页可查早期记录。
- [ ] python -m pytest tests/test_calibration_rehearsals.py -q 先核对缺接口导致失败。
- [ ] 实现服务端来源复核、按冻结数据导出，CSV 防表格公式注入；两个入口共用一个详情页；历史证书保持原查询。更新现状文档与待办。
- [ ] 定点重跑通过，再 npm run build 和后端 python -m pytest -q。稳定输入下只跑一次最终全量；失败逐项核基线，保留原始结果。
- [ ] 可见 Chrome 在隔离全模拟系统按设计四项验收，核对 96 项、480 样本、接线、应用引用、PDF、CSV 及恢复。确认日常库无占用、全模拟且可安全加载时再验日常库，未验则列明。提交 feat(P2-153): 校准演练报告。
- [ ] 整体独立审查、按流程创建一个 PR 和跟踪最新提交外审，合并与部署分开。
