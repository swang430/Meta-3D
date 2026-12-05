# VRT-103 两项功能问题：离线修复核对

先红：按真实 ORM 冻结层级制造用例与执行器参数不同、采窗摘要冲突及缺失执行参数，及写小区后不能确认关闭；原版四项失败、两个初态占用对照通过。

历史来源沿用测量执行器的 frozen_mac_profile_from_adapter_freeze，读取 compatibility.requirements.mac_profile，并核对测量阶段 sampling.mac_profile_digest。两者缺任一项或摘要不同，帧结构保留未知，准备拒绝发射；不再拿用例面板上的调度配置代替实际执行配置。此验证使用独立 SQLite 的完整结构样本，未恢复现场历史行。

运行器在同一可重入 HAL 协调锁内，先经带停止门的 F64 连接租约只读检查工程，再只读连接 CMW 核对小区。预检拒绝不进入会主动停发的 CMW 归还路径。确认 F64 CLOSED、小区 OFF 后使用原有双设备远控租约执行。若已有工程仅 STOPPED，必须由原操作者关闭后重试，不能覆盖。独立停发配置只读 F64，允许 STOPPED 原样保留。已开始修改小区后的异常和取消，一律试停该小区并回读；在开始加载本次工程前不停止或卸载 F64。关闭未确认时保存仅小区的停止复核，独立配置接口会给出复核执行编号；复核不接管 F64。

定点回归命令同 task-1-report.md 的六个测试文件：74 passed, 148 warnings in 14.34s。追加脚本化 STOPPED/RUNNING 占用不接管后重跑 tests/test_vrt_lte_conducted.py -k highway：1 passed, 7 deselected, 50 warnings in 1.31s。独立接口的清理失败、记录与复核经过 HTTP 和临时 SQLite；脚本化运行器检查租约请求和写入次序，远控获取并非现场实测。未跑全量、未访问现场服务、数据库或硬件，无新增仪器指令。
# 追加复审：工程接管前响应停止

末次 CLOSED 查询返回前注入停止请求。修前脚本化高速集成失败：load_local_scenario 总计调用两次（应只有之前成功的运行调用一次）；修后同一用例 1 passed, 7 deselected, 50 warnings in 1.30s。断言停止小区且回读确认，未再次加载、停播或卸载工程。新增检查位于配置后及末次回读后、登记工程所有权前；无其他功能改动。
