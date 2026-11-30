# M5 后端隔离回归

从仓库根目录进入 `api-service`，在同一个终端执行以下命令。测试目录由系统新建，不使用工作台的数据库。保留 `/tmp/` 前缀，不转换为 macOS 的 `/private/tmp/`：部分拓扑测试会在创建数据前核对这个前缀。

```sh
cd api-service
regression_dir=$(mktemp -d /tmp/meta3d-regression-XXXXXX) || exit 1
env DATABASE_URL="sqlite:///$regression_dir/api.sqlite" USE_MOCK_INSTRUMENTS=true \
  BOOTSTRAP_ON_STARTUP=true META3D_CHANNEL_DATA_DIR="$regression_dir/channels" \
  LOG_DIR="$regression_dir/logs" PYTHONHASHSEED=1 \
  sandbox-exec -p '(version 1)(allow default)(deny network-outbound)(allow network-outbound (remote ip "localhost:*"))' \
  .venv/bin/python -m pytest -q --color=no --tb=short -o log_cli=false
```

需要信道生成器的测试使用本机已安装的 ChannelEgine。若它不在默认位置，运行前设置 `CHANNEL_ENGINE_PATH` 为该仓库的实际路径。模拟和网络隔离均不能代替现场验收。
