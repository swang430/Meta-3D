# 末轮功率核查跨过截止：部分完成

以 e8f862e4 的后端为基线。只改真实 LTE 传导诊断的终态解释：已经提交本次独立 CMW 指定小区下行窗口，最后一次运行功率核查在截止前进入、跨过冻结的截止时刻，F64 明确回读 STOPPED，且退出过程中停止小区、禁用输出、停播和卸载都得到确认时，用一次数据库状态转换写入 stopped 与 diagnostic_result=partial。查询状态、执行详情、历史列表返回同一结果；不为此生成正式报告、合成读数或写满 100%。

诊断运行中逐项检查同一单调时钟；对已返回的功率先验证数值及上限，再决定是否开始下一项。F64 运行输出功率查询原先把所有非运行状态都折叠为无值，现在仅对主动区分的调用者保留原查询明确读到的 STOPPED；没有新增仪器命令。原错误、超限、未知与提前停播不靠异常文案猜测。综合监测采到的非运行状态没有单独的采样时刻，不能倒推它正好在截止时发生。

代码能识别的是“跨过已知截止后确认已停播”，不是“仪器证明自然停播”。其他人同时停播与工程自然结束如果产生完全相同的设备证据，软件无法区分，不作因果承诺。已知故障仍失败；无已保存、可信独立窗口不能部分完成；人工停止另记。普通窗口间到达截止未中断功率核查，维持原完成规则。失败路径不会提前写 partial，清理未确认保留原排他与停止复核。

先红：新增九分支在未修改的后端上 9 failed, 50 warnings in 9.81s。其中有可用窗口后在功率轮询跨界的路径误存 completed；其他基线缺少区分结果的接口字段。修后最初九分支 9 passed, 50 warnings in 9.70s。追加 F64 原查询明确 STOPPED、提前 STOPPED、综合监测已读出提前停播，并保留旧驱动默认返回语义和未知状态对照。

最终定点命令（api-service 目录）：

```sh
.venv/bin/python -m pytest -q -o log_cli=false --show-capture=no --tb=short tests/test_vrt_cmw_network_sources.py tests/test_vrt_lte_conducted.py tests/test_vrt_hardware_playback.py tests/test_vrt_hardware_provenance.py tests/test_b41_auto_power.py tests/test_vrt_conducted_preparation.py tests/test_b41_idle_cell_configuration.py tests/test_vrt_shutdown_exclusion.py tests/test_vrt_diagnostic_partial.py tests/test_road_test_executions.py
```

129 passed, 216 warnings in 31.81s。包含传导 OpenAPI 与运行时结构一致性检查。独立临时 SQLite、显式模拟环境、测试设备/脚本化回执、阻止非回环出站以及本机工作端口；新增终态测试中的独立窗口是明确构造的数据库夹具，不代表现场实测。未运行全量或接触现场。
