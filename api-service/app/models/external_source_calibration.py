"""P1-108 外部信号源半自动校准会话持久化模型（不改旧表，不伪造 F64 交互记录）。"""
import uuid
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, func
from sqlalchemy.dialects.postgresql import UUID

from app.db.database import Base


class ExternalSourceCalibrationSession(Base):
    """记录一次外部信号源半自动校准的接法、参考测量、停发确认、通路测量与清理状态。"""

    __tablename__ = "external_source_calibration_sessions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lab_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False, index=True)
    topology_id = Column(UUID(as_uuid=True), ForeignKey("switch_topologies.id"), nullable=False)
    topology_revision = Column(Integer, nullable=False)
    operating_mode = Column(String(100), nullable=False)
    chain_id = Column(String(500), nullable=False)
    route_digest = Column(String(64), nullable=False)
    ce_port = Column(String(100), nullable=False)
    probe_id = Column(Integer, nullable=False)
    polarization = Column(String(10), nullable=False)
    stage = Column(String(40), nullable=False, default="setup")
    measurement_provenance = Column(String(32), nullable=False, default="simulated")
    session_payload = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(String(200), nullable=True)
