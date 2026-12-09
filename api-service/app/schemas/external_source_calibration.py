"""P1-108 外部信号源半自动校准的数据契约。"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas._datetime import UTCDateTime

SessionStage = Literal[
    "setup",
    "reference_running",
    "reference_done",
    "rewire_ready",
    "route_running",
    "completed",
    "cancelled",
    "failed",
    "cleanup_unconfirmed",
]

SimulatedFaultMode = Literal["none", "busy", "cancel", "stop_unconfirmed"]


class CreateExternalSourceSessionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    topology_id: UUID
    operating_mode: str = Field(min_length=1, max_length=100)
    chain_id: str = Field(min_length=1, max_length=500)
    frequencies_mhz: list[float] = Field(min_length=1, max_length=64)
    requested_source_power_dbm: float = Field(ge=-60.0, le=20.0, allow_inf_nan=False)
    sample_count: int = Field(default=3, ge=2, le=20)

    # 外部源、接收仪、物理参考面与接收线缆声明
    external_source_label: str = Field(min_length=1, max_length=300)
    receiver_label: str = Field(min_length=1, max_length=300)
    injection_connector: str = Field(min_length=1, max_length=300)
    reference_antenna_description: str = Field(min_length=1, max_length=300)
    reference_antenna_position: str = Field(min_length=1, max_length=300)
    receive_cable_loss_db: float | None = Field(default=None, allow_inf_nan=False)
    receive_cable_source: str | None = Field(default=None, max_length=300)
    reference_cable_loss_db: float = Field(default=0.0, allow_inf_nan=False)
    reference_cable_source: str | None = Field(default=None, max_length=300)
    use_mock: bool = True

    @field_validator("frequencies_mhz")
    @classmethod
    def check_frequencies(cls, values: list[float]) -> list[float]:
        for freq in values:
            if freq <= 0:
                raise ValueError("所有目标频点必须大于零（MHz）")
        return values


class RunExternalSourceStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # 仅全模拟驱动演练时生效；真实驱动下拒绝注入演练故障。
    simulated_fault: SimulatedFaultMode = "none"
    # 模拟驱动下可显式指定预期整条净损耗（支持正衰减与负净增益验证），默认 25.0 dB。
    simulated_path_loss_db: float = Field(default=25.0, allow_inf_nan=False)
    # 改接后运行被测通路前，操作员必须明确勾选已完成按图改接。
    rewire_confirmed: bool = False


class ExternalSourceWiringGuide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference_setup: str
    route_setup: str
    outputs_to_stop_before_rewire: list[str]
    coverage_boundary: str


class ExternalSourceCleanupState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_stop_confirmed: bool
    control_released: bool
    safe_to_rewire: bool
    last_stop_error: str | None = None
    stop_checked_at: UTCDateTime | None = None


class ExternalSourceReferencePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frequency_mhz: float
    requested_source_power_dbm: float
    measured_receiver_dbm: float
    reference_cable_loss_db: float
    injected_power_dbm: float
    raw_samples_dbm: list[float]
    measured_at: UTCDateTime
    provenance: Literal["simulated", "real"]


class ExternalSourceRoutePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    frequency_mhz: float
    injected_power_dbm: float
    received_dbm: float
    receive_cable_loss_db: float | None = None
    receive_cable_source: str | None = None
    net_loss_db: float | None = None
    sample_std_db: float | None = None
    raw_samples_dbm: list[float]
    measured_at: UTCDateTime
    provenance: Literal["simulated", "real"]


class ExternalSourceSessionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    lab_id: UUID
    topology_id: UUID
    topology_revision: int
    operating_mode: str
    chain_id: str
    route_digest: str
    ce_port: str
    probe_id: int
    polarization: str
    stage: SessionStage
    measurement_provenance: Literal["simulated", "real"]
    formal_adoption_eligible: Literal[False] = False
    frequencies_mhz: list[float]
    wiring_guide: ExternalSourceWiringGuide
    cleanup_state: ExternalSourceCleanupState
    reference_readings: dict[str, ExternalSourceReferencePoint]
    route_readings: dict[str, ExternalSourceRoutePoint]
    missing_items: list[str]
    warnings: list[str]
    error: str | None = None
    external_source_label: str
    receiver_label: str
    injection_connector: str
    reference_antenna_description: str
    reference_antenna_position: str
    receive_cable_loss_db: float | None = None
    receive_cable_source: str | None = None
    created_at: UTCDateTime
    updated_at: UTCDateTime
