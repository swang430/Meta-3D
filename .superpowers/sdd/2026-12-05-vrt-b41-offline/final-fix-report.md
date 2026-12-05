# 传导诊断累计终审修复

后端修复起点 34495a05；工作区父提交 d2dabab0 仅多一项操作文档。没有变更历史执行、正式校准规则、其他模式或仪器命令。

- 正式 LTE 即使有适用的四路校准，准备记录仍可创建，但标为不可启动，提示改选 B41 两发两收诊断与独立仪表下行窗口。旧的 ready 快照也须经过当前准备核查；直接调用运行器遇到正式 LTE 或 FTP 目标在获取设备租约前即退出。单独配置停发小区与执行资格分开。
- 独立配置在初态检查通过、首次硬件写入前提交仅针对原小区的停止复核记录，成功回读解除排他；未能确认关闭则保留原记录和复核编号，不接管 F64。测试在首写处从第二个数据库会话读取记录，另模拟丢失后续回调、清空内存排他、从库重建并复核。没有实际杀死进程或接入硬件。
- 播放循环用播放开始时的同一单调时钟判定截止；窗后重新计算等待时间。测试在第一份完整窗口入库后将时钟推到截止，检查正常完成、未多等、未再查询播放状态，且停止卸载。跨期不记，截止前停播或人工中断不当作完成。
- 修复五项旧测试的设备替身：补齐原小区标识和停发回读，要求测试配置拒绝的用例从真正 CLOSED 的工程开始。保留工作点、指令参数、端口和关闭的具体断言。

离线定点验证：每次使用新的临时 SQLite 与日志目录、USE_MOCK_INSTRUMENTS=true；sandbox-exec 禁止非回环出站及本机工作服务端口；所有脚本化设备回执仅证明离线行为。

修前先跑新断言加原夹具：7 failed, 20 passed, 87 warnings in 3.96s（五项旧夹具，首写前查不到恢复记录，过期后仍查播放状态）。追加的启动旧快照、直接运行器入口及完整窗后跳到截止的断言也包含在末次结果中。

末次定点命令（api-service 目录，通过上述隔离环境启动）：

```sh
.venv/bin/python -m pytest -q -o log_cli=false --show-capture=no --tb=short tests/test_vrt_cmw_network_sources.py tests/test_vrt_lte_conducted.py tests/test_vrt_hardware_playback.py tests/test_vrt_hardware_provenance.py tests/test_b41_auto_power.py tests/test_vrt_conducted_preparation.py tests/test_b41_idle_cell_configuration.py tests/test_vrt_shutdown_exclusion.py
```

结果：82 passed, 159 warnings in 16.47s。未运行全量；不代表真机、现场或正式验收。
