"""Application configuration"""
import logging
from pathlib import Path

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings
from typing import Any, ClassVar, Literal, Optional

logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    """Application settings"""

    meta3d_channel_data_dir: Path = Path(__file__).resolve().parents[1] / "data"

    # Application
    app_name: str = "Meta-3D OTA API"
    # 版本是构建属性，不是部署配置 —— ClassVar 让 BaseSettings 不再从环境 / .env 读它
    # （2026-08-23 实测 .env 的 APP_VERSION=1.0.0 会静默覆盖，运行时报假版本）。
    # 阶段性 release（日常测试用）；1.0.0 留给 first-call 现场通过后。
    app_version: ClassVar[str] = "0.9.0"

    @model_validator(mode="before")
    @classmethod
    def _ignore_legacy_app_version_input(cls, data: Any) -> Any:
        """旧 .env / README 里残留的 APP_VERSION 只忽略、不致命。

        ClassVar 让它不再是字段，但 BaseSettings 默认 extra="forbid"，.env 里的旧键会
        直接抛 extra_forbidden 让 API 起不来（内审 2026-08-23 抓出：爆炸半径从"报假
        版本"升级成"进程拒绝启动"）。这里把该键弹掉并 warning 一句；其它键照常校验。
        """
        if isinstance(data, dict) and "app_version" in data:
            data = {k: v for k, v in data.items() if k != "app_version"}
            logger.warning(
                "配置里的 APP_VERSION 已忽略：版本号是构建属性，唯一真值源 = app/config.py "
                "(app_version=%s)；请从 .env 删除该行", cls.app_version,
            )
        return data
    debug: bool = True

    # The application currently has no service-wide authentication gate.
    auth_mode: Literal["optional", "disabled"] = "optional"

    @field_validator("auth_mode", mode="before")
    @classmethod
    def _require_external_access_control(cls, value):
        if value == "required":
            raise ValueError("当前业务接口未实施统一身份认证。需要对外开放时，请使用有身份认证的网关并隔离后端端口")
        return value

    # Database
    database_url: str = "postgresql+psycopg2://meta3d@localhost:5432/meta3d_ota"

    @field_validator("database_url")
    @classmethod
    def _select_declared_postgres_driver(cls, value: str) -> str:
        """旧配置未指定驱动时沿用已声明的psycopg2；显式选择不改写。"""
        if value.startswith("postgresql://"):
            return "postgresql+psycopg2://" + value[len("postgresql://"):]
        return value

    # For SQLite (development fallback)
    # database_url: str = "sqlite:///./meta3d_ota.db"

    training_workspace: bool = False

    @model_validator(mode="after")
    def _check_training_database(self):
        from sqlalchemy.engine import make_url
        url = make_url(self.database_url)
        if self.training_workspace:
            if (not self.use_mock_instruments or url.get_backend_name() != "postgresql"
                    or url.database != "meta3d_mock" or url.username != "meta3d_trainer"
                    or url.host not in {"localhost", "127.0.0.1"} or url.query):
                raise ValueError("培训环境需要本机独立模拟库 meta3d_mock、培训账号和模拟仪表。")
        elif url.database == "meta3d_mock" or "meta3d_mock" in url.normalized_query.get("dbname", ()):
            raise ValueError("模拟培训库只能从培训入口启动。")
        return self

    # API
    api_v1_prefix: str = "/api/v1"

    # CORS
    cors_origins: list[str] = [
        "http://localhost:5173",  # Vite dev server
        "http://localhost:3000",  # Alternative dev port
        "http://localhost:8080",
    ]

    # Mock instruments (for development without hardware)
    use_mock_instruments: bool = True

    # Human-facing filenames/tokens use the operator site's wall clock. DB/API
    # timestamps remain UTC. Override with OPERATOR_TIMEZONE at deployment.
    operator_timezone: str = "Asia/Shanghai"

    # Bootstrap (DB factory-defaults seeder) — runs on lifespan startup
    # after init_db(). Escape hatch for ops who want to manage seed data
    # out-of-band (e.g. by running `python -m scripts.bootstrap` from
    # their own deploy script).
    bootstrap_on_startup: bool = True

    # Calibration settings
    calibration_data_path: str = "./calibration_data"
    certificate_output_path: str = "./certificates"

    # Logging
    log_dir: str = "./logs"              # 日志文件输出目录
    log_retention_days: int = 30         # 日志文件保留天数
    log_scpi_enabled: bool = True        # 是否启用 SCPI 仪器通信专用日志
    log_db_enabled: bool = True          # 是否启用数据库 SQL 查询日志
    # SCPI 响应体写进 scpi.log 的最大字符数, 超出截断并显式标记
    # (P1-30; 原为硬编码 200 且无标记 —— 实测 22,914 条 real 模式 RX 恰好
    #  200 字符, 长响应从未在日志里露过全貌)。现场磁盘吃紧可调回 200。
    log_scpi_resp_max: int = 2000

    class Config:
        env_file = ".env"
        case_sensitive = False


settings = Settings()
