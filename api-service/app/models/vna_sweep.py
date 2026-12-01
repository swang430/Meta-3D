"""永久保存每次导入时的原始字节和接线快照。导入不写正式补偿表。"""
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, LargeBinary, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import deferred

from app.db.database import Base


class VnaSweep(Base):
    __tablename__ = "vna_sweep_imports"
    id = Column(UUID(as_uuid=True), primary_key=True)
    lab_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False, index=True)
    topology_id = Column(UUID(as_uuid=True), nullable=False)
    revision = Column(Integer, nullable=False)
    connection_id = Column(String, nullable=False)
    filename = Column(String, nullable=False)
    sha256 = Column(String(64), nullable=False)
    details = Column(JSON, nullable=False)
    raw = deferred(Column(LargeBinary, nullable=False))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
