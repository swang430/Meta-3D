# P2-144 ～ P2-150：虚拟路测界面回归记录

[PR #686](https://github.com/swang430/Meta-3D/pull/686) · [设计及样本摘要](../superpowers/specs/2026-12-12-vrt-gui-regression-design.md) · [可见 Chrome 运行方式](../../gui/test/user_journeys/README.md)

## 范围

用原始 RT聚簇样本_2 压缩包和上轮 mock-design.json（4 输入、16 个双极化模拟探头、32 输出）。每组使用新 SQLite；升级组仅在本组内共用数据库。现场服务、现场配置和物理仪器均不参与。启动后核对实际加载的七类驱动，服务子进程网络仅限本机回环。Mock 用来检查操作流程，吞吐量生成方式未调整。数字孪生独立使用软件模型，不验证模型精度。未验证 PostgreSQL 并发或现场性能。无仪器命令和语义变化，NotebookLM 不适用。

## 可见 Chrome

Chrome 158.0.8127.108，ChannelEgine 27dfbf35。按上述运行方式加入 `--headed`，不指定 `--suites`；独立 Chrome 上下文在界面保存、执行、回看、下载，未替换请求。默认四组共 39 项通过，退出 0。旧版误报复现是反例符合预期，不是旧版功能正常。

| 路径 | 产品版本 | 通过数 | 观察 |
|---|---|---:|---|
| 首次使用和工程 | 53c8a51c | 21 | 草稿、建例、拒绝不匹配的基站、模拟校准、换件、同源传导与空口、主控台回看、孪生三条路径 |
| LTE | fee76d48 | 3 | 新建、重开、模拟执行及完成提示 |
| 跨版本 | 61172519 → fee76d48 | 6 + 5 | 恢复草稿、复制修改、重跑；升级前执行和报告行摘要均保留，旧 PDF 的 SHA-256 仍为 `515874d5872d9f997f5dbe9f186740bcc03669d3b1aae7ed6a49c0120c7e0aaf` |
| 标准 CDL-C | 546b5f60 | 4 | 3500、1842 MHz 校准范围隔离；改变输出 1 后旧校准不可选 |

首轮从“我的报告”按同名标题下载，拿到的是另一条空口记录。列表增加完整执行编号后按编号定位，主控台、执行详情和归档一一对应。以下是四组运行中的样本，非现场运行记录。

- 传导 `bf969f1d-846b-4f8f-8361-3321b2f0adec`：工程包摘要前缀 `c87ea2e77418`，1 秒选段，原轨迹时间未知；9 页 PDF。
- 空口 `7e479dd6-053a-43d7-8a79-5ff709b9ee9b`：工程包摘要前缀 `005d25364be8`；工程 38 帧，按假定恒速 5 m/s 推算 36.183 秒，不是道路预设的 66.6 秒；19 页 PDF。
- 两者 PDF 中的工程版本和完整包摘要均与对应执行一致。从执行和“我的报告”下载的文件逐字节相同。模拟进度不是设备时钟，不计入实测判定；抽取每页文本，未见空白页。个别无数据的章节仅显示标题和缺项提示。
- 数字孪生：5 倍速在页播放，66.6 秒路线实际耗时 13.322 秒；原速离页执行 `420261f0-2fa9-4009-8014-17263096daed`，实际耗时 66.605 秒，主控台回看确认已自然结束且已归档。20、40、60 秒人工注记均已触发，不是实测切换。提前停止时三条均未触发。三次均核对了两处下载的 PDF。

## 修复后复验

全量启动时版本为 `53c8a51c`。其后 `fee76d48` 处理首个航点前停止仍要显示注记，并让报告恢复检查覆盖现有的校准撤销条件；`546b5f60` 避免新函数名包含已删除的接口名。两次修改只涉及三个前端源文件和一份界面测试。两次提交均未改后端及发布接口文件。

- 在 `546b5f60` 对当前版使用同样的原件重新生成工程，传导 `1d7c2359-08c9-47de-b1b2-7ca52b3c68fd`、空口 `527fa9de-9a66-43c9-a481-a61958633066` 均核对执行与归档的关联、报告中的工程版本和摘要。新生成包的摘要分别以 `b933e05dba15`、`a67036f84d23` 开头；逐次与当次工程比对，不跨次混用。
- 前端：`node --test gui/test/report*.test.ts gui/test/dashboard*.test.ts gui/src/features/Dashboard/*.test.ts gui/test/vrtNumber.test.mjs`，39 项通过；`npm --prefix gui run build` 成功，13.44 秒，保留大分块和动态导入提示。基线 `e026f5c1` 的报告恢复两条检查也无法识别既有撤销条件，本次校正了检查，保留原有约束。
- 内审修复包含：归档重试晚到不覆盖成功文件、状态与日志同时提交、旧工程与报告兼容、按执行编号识别同名报告、首个样本前停止可回看注记。内审后按影响面复查。未运行涉及真实仪器的测试。
- 同一可见 Chrome 入口加 `--suites current`，`546b5f60` 的 21 项全部通过，退出 0。离页执行 `a723ed84-6d32-45d9-ad08-c4c35a7d538e` 自然结束，实际耗时 66.605 秒；提前停止为 0.127 秒。在五份 PDF 的每页均能抽取非空文本。

## 后端回归

共享状态、并发和接口涉及全量。使用 Python 3.13.14，在 api-service 下、每次新建临时 SQLite，应用导入前设置 `USE_MOCK_INSTRUMENTS=true`、`DATABASE_URL`、日志和工程临时目录，网络仅限本机回环。下文的 `$OUT` 为本轮输出目录。早期开发版 `5ecceffd` 因内审修复会改变输入主动中止（821 通过、4 跳过，退出 2），不作为通过证据。

```sh
python -m pytest -o addopts= -o log_cli=false -q --disable-warnings --show-capture=no --tb=short --junitxml="$OUT/stable.xml" --log-file="$OUT/stable.log" --log-file-level=WARNING
```

- 全量期间后端树 `1d7fe6f6fc9990e687f6b61127054a0965b608bb`，接口树 `de993e0a69120fe0291f8fa20cb3894e5c8b3317` 不变。期间发生上述前端局部变化，不把全量写成最后提交全绿。
- `test_dead_handwritten_live_contract_clients_are_removed`：新请求函数名包含已移除接口的名称。改名为 `listRecentExecutions`，不改规则。以上 pytest 命令去掉三个日志输出选项并加 `-p no:cacheprovider tests/test_p3_18_handwritten_type_recursive_audit.py tests/test_p1_36_execution_id.py tests/test_p3_14_contract_closeout.py tests/test_p2_45_single_qualification_gate.py tests/test_rule_gates.py tests/test_arch1_history_resource.py`，130 项通过、95 警告，8.59 秒，退出 0。
- `test_fresh_alembic_head`：隔离目录未提供相对路径 `.venv/bin/alembic`，子进程未能创建。补上同一环境的本地依赖链接，不改迁移或测试。以上 pytest 命令去掉三个日志输出选项并加 `-p no:cacheprovider tests/test_pc04a5b_revision_migration.py`，2 项通过、40 警告，0.54 秒，退出 0。

全量最终统计、后续增量复验和各轮外审以本页顶部链接的 PR 记录为准。
