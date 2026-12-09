"""EMQuest 输出校准导入、逐路核对、采用与撤销的数据契约。"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from app.schemas._datetime import UTCDateTime
from app.schemas.route_calibration import RouteSelection

ImportRole = Literal[
    "output_v",
    "output_h",
    "output_mixed",
    "input_cal",
    "loopback_cable",
    "raw_attachment",
    "compiled_rsp",
    "reference_antenna_doc",
]

ReviewStatus = Literal["pending_review", "approved", "rejected"]
LoopbackStatus = Literal["verified_deducted", "not_applicable", "unknown"]
ReferencePlaneAlignment = Literal[
    "already_at_reference_antenna_output",
    "restored_with_antenna_gain",
    "unverified",
]
AntennaCorrectionSign = Literal["subtracted_in_emquest", "added_in_emquest"]
CompensationLocation = Literal[
    "channel_engine_only",
    "f64_output_loss",
    "emquest_project",
    "multiple_or_duplicate",
    "unknown",
]


class EmquestImportSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    lab_id: UUID
    batch_key: UUID
    topology_id: UUID
    topology_revision: int
    operating_mode: str
    role: ImportRole
    filename: str
    sha256: str
    polarization_hint: str | None = None
    measured_at: UTCDateTime | None = None
    duplicate_of_import_id: UUID | None = None
    ports: list[int] = Field(default_factory=list)
    frequencies_mhz: list[float] = Field(default_factory=list)
    test_method: str | None = None
    test_start_time_raw: str | None = None
    test_end_time_raw: str | None = None
    header_time_has_tz: bool = False
    consistency_notes: list[str] = Field(default_factory=list)
    found_sections: list[str] = Field(default_factory=list)
    imported_at: UTCDateTime
    imported_by: str | None = None


class EmquestImportDetail(EmquestImportSummary):
    external_gain_values: dict[str, dict[str, float]] = Field(default_factory=dict)
    auxiliary_sections: dict[str, Any] = Field(default_factory=dict)
    comments: str | None = None


class EmquestBatchImportResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    batch_key: UUID
    files: list[EmquestImportSummary]
    duplicate_notices: list[str] = Field(default_factory=list)


class UpsertEmquestRouteReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    import_id: UUID
    topology_id: UUID
    operating_mode: str = Field(min_length=1, max_length=100)
    chain_id: str = Field(min_length=1, max_length=500)
    file_port: int = Field(gt=0)
    frequency_mhz: float = Field(gt=0, allow_inf_nan=False)

    # 工程师核对项
    measured_at: UTCDateTime | None = None
    measured_at_basis: str | None = Field(default=None, max_length=500)
    link_endpoints_verified: bool = False
    link_endpoints_note: str | None = Field(default=None, max_length=500)
    pa_state_verified: bool = False
    pa_state_note: str | None = Field(default=None, max_length=500)
    reference_antenna_description: str | None = Field(default=None, max_length=500)
    reference_antenna_position: str | None = Field(default=None, max_length=500)
    loopback_correction_status: LoopbackStatus = "unknown"
    loopback_correction_note: str | None = Field(default=None, max_length=500)
    validity_basis: str | None = Field(default=None, max_length=1000)

    # 参考面对齐与参考天线修正查明
    reference_plane_alignment: ReferencePlaneAlignment = "unverified"
    reference_plane_evidence: str | None = Field(default=None, max_length=1000)
    reference_antenna_gain_db: float | None = Field(default=None, allow_inf_nan=False)
    reference_antenna_correction_sign: AntennaCorrectionSign | None = None
    reference_antenna_gain_source: str | None = Field(default=None, max_length=500)

    # 补偿施加位置与查重
    compensation_location: CompensationLocation = "unknown"
    duplicate_compensation_checked: bool = False
    compensation_location_evidence: str | None = Field(default=None, max_length=1000)

    # 关联同批辅助资料 ID（输入校准、环回线、.raw、参考天线资料等）
    related_import_ids: list[UUID] = Field(default_factory=list)
    desired_status: ReviewStatus = "pending_review"
    reviewer_note: str | None = Field(default=None, max_length=1000)

    @field_validator("measured_at")
    @classmethod
    def ensure_tz(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("原始测量时间必须包含时区信息")
        return value.astimezone(timezone.utc)


class EmquestRouteReviewSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    lab_id: UUID
    import_id: UUID
    import_filename: str
    import_sha256: str
    batch_key: UUID
    topology_id: UUID
    operating_mode: str
    chain_id: str
    route_digest: str
    ce_port: str
    probe_id: int
    polarization: str
    file_port: int
    frequency_mhz: float
    external_gain_db: float
    net_loss_db: float | None = None
    measured_at: UTCDateTime | None = None
    status: ReviewStatus
    missing_items: list[str]
    replacement_blockers: list[str]
    review_payload: dict[str, JsonValue]
    version: int
    reviewed_at: UTCDateTime | None = None
    reviewed_by: str | None = None
    imported_at: UTCDateTime | None = None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class EmquestAdoptionPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review: EmquestRouteReviewSummary
    selection: RouteSelection | None = None
    expected_current_adoption_id: UUID | None = None
    old_value_db: float | None = Field(default=None, allow_inf_nan=False)
    new_net_loss_db: float | None = Field(default=None, allow_inf_nan=False)
    delta_db: float | None = Field(default=None, allow_inf_nan=False)
    eligible_for_adoption: bool
    blockers: list[str]
    warnings: list[str]


class ConfirmEmquestAdoptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_id: UUID
    review_version: int = Field(ge=1)
    route_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    expected_current_adoption_id: UUID | None = None
    idempotency_key: UUID
    confirmed: Literal[True]
    adoption_valid_until: UTCDateTime

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirmed(cls, value: Any) -> bool:
        if value is not True:
            raise ValueError("必须明确确认采用")
        return True

    @field_validator("adoption_valid_until")
    @classmethod
    def aware_deadline(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("选用截止时间必须包含时区")
        return value.astimezone(timezone.utc)


class EmquestAdoptionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    predecessor_id: UUID | None = None
    source_origin: Literal["emquest_output_import"] = "emquest_output_import"
    review_id: UUID
    review_version: int
    import_id: UUID
    import_filename: str
    import_sha256: str
    selection_snapshot: RouteSelection
    method: Literal["emquest_external_gain_import"] = "emquest_external_gain_import"
    file_port: int
    frequency_mhz: float = Field(allow_inf_nan=False)
    external_gain_db: float = Field(allow_inf_nan=False)
    net_loss_db: float = Field(allow_inf_nan=False)
    measured_at: UTCDateTime
    imported_at: UTCDateTime
    reviewed_at: UTCDateTime
    coverage_snapshot: dict[str, JsonValue]
    reference_snapshot: dict[str, JsonValue]
    reference_plane_snapshot: dict[str, JsonValue]
    compensation_location_snapshot: dict[str, JsonValue]
    adoption_evidence_snapshot: dict[str, JsonValue]
    operator_confirmed: Literal[True] = True
    certification_status: Literal["unknown"] = "unknown"
    confirmed_at: UTCDateTime
    confirmed_by: str | None = None


class RevokeEmquestAdoptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    confirmed: Literal[True]
    reason: str = Field(min_length=1, max_length=2000)

    @field_validator("confirmed", mode="before")
    @classmethod
    def explicit_confirm(cls, value: Any) -> bool:
        if value is not True:
            raise ValueError("必须明确确认撤销该次导入采用的后续选用")
        return True


class EmquestRevocationRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    lab_profile_id: UUID
    adoption_id: UUID
    review_id: UUID
    reason: str
    revoked_at: UTCDateTime
    revoked_by: str | None = None


class EmquestCoverageGapRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chain_id: str
    ce_port: str
    probe_id: int
    polarization: str
    route_digest: str
    status: Literal[
        "adopted",
        "approved_not_adopted",
        "pending_review",
        "missing_port_mapping",
        "missing_frequency",
        "needs_retest_replaced",
        "rejected",
    ]
    file_port: int | None = None
    import_filename: str | None = None
    import_sha256: str | None = None
    external_gain_db: float | None = None
    net_loss_db: float | None = None
    review_id: UUID | None = None
    adoption_id: UUID | None = None
    missing_items: list[str] = Field(default_factory=list)
    recommendation: str


class EmquestCoverageGapReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lab_profile_id: UUID
    topology_id: UUID
    operating_mode: str
    target_frequency_mhz: float
    total_routes: int
    adopted_count: int
    approved_not_adopted_count: int
    pending_review_count: int
    missing_mapping_count: int
    missing_frequency_count: int
    needs_retest_count: int
    rows: list[EmquestCoverageGapRow]
    retest_checklist: list[str]
