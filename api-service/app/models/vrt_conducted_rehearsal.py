"""只存传导演练，不参与逐端口实测校准的查找或采用。"""
from sqlalchemy import JSON, Column, DateTime, String, UniqueConstraint, Uuid

from app.db.database import Base


class VrtConductedRehearsal(Base):
    __tablename__ = "vrt_conducted_rehearsals"
    __table_args__ = (UniqueConstraint("lab_id", "idempotency_key", name="uq_vrt_rehearsal_lab_key"),)

    id = Column(Uuid, primary_key=True)
    lab_id = Column(Uuid, nullable=False)
    idempotency_key = Column(Uuid, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    evidence = Column(JSON, nullable=False)
    sha256 = Column(String(64), nullable=False)
