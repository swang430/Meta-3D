"""EMQuest 历史输出校准导入、逐路核对、不可变采用与撤销表。

导入原件和待核对记录不直接进入正式补偿；只有经过现场审核并确认采用的记录
才会写入不可变采用表并推进选择指针。不伪造任何仪器交互记录。
"""
import uuid
from sqlalchemy import (
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    LargeBinary,
    String,
    UniqueConstraint,
    event,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import deferred

from app.db.database import Base


class EmquestOutputImport(Base):
    """永久保存同批导入的 EMQuest 输出 CSV 及关联原始/参考资料原件。"""

    __tablename__ = "emquest_output_imports"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lab_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False, index=True)
    batch_key = Column(UUID(as_uuid=True), nullable=False, index=True)
    topology_id = Column(UUID(as_uuid=True), ForeignKey("switch_topologies.id"), nullable=False)
    topology_revision = Column(Integer, nullable=False)
    operating_mode = Column(String(100), nullable=False)
    role = Column(String(40), nullable=False)
    filename = Column(String(500), nullable=False)
    sha256 = Column(String(64), nullable=False, index=True)
    polarization_hint = Column(String(10), nullable=True)
    measured_at = Column(DateTime(timezone=True), nullable=True)
    metadata_json = Column(JSON, nullable=False)
    external_gain_json = Column(JSON, nullable=True)
    raw = deferred(Column(LargeBinary, nullable=False))
    imported_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    imported_by = Column(String(200), nullable=True)


class EmquestRouteReview(Base):
    """逐路逐频映射与审核记录；缺项路径可保存为 pending_review（待核对）。"""

    __tablename__ = "emquest_route_reviews"
    __table_args__ = (
        UniqueConstraint(
            "lab_id",
            "topology_id",
            "operating_mode",
            "import_id",
            "chain_id",
            "frequency_mhz",
            name="uq_emquest_review_scope_import_chain_freq",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lab_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False, index=True)
    import_id = Column(UUID(as_uuid=True), ForeignKey("emquest_output_imports.id"), nullable=False, index=True)
    batch_key = Column(UUID(as_uuid=True), nullable=False, index=True)
    topology_id = Column(UUID(as_uuid=True), ForeignKey("switch_topologies.id"), nullable=False)
    operating_mode = Column(String(100), nullable=False)
    chain_id = Column(String(500), nullable=False)
    route_digest = Column(String(64), nullable=False)
    ce_port = Column(String(100), nullable=False)
    probe_id = Column(Integer, nullable=False)
    polarization = Column(String(10), nullable=False)
    file_port = Column(Integer, nullable=False)
    frequency_mhz = Column(Float, nullable=False)
    external_gain_db = Column(Float, nullable=False)
    net_loss_db = Column(Float, nullable=True)
    measured_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(32), nullable=False, default="pending_review")
    review_payload = Column(JSON, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_by = Column(String(200), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class EmquestRouteAdoption(Base):
    """EMQuest 导入来源的不可变采用记录；追加写入，禁止修改或删除。"""

    __tablename__ = "emquest_route_adoptions"
    __table_args__ = (
        UniqueConstraint("lab_profile_id", "idempotency_key", name="uq_emquest_adoption_idempotency"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lab_profile_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False, index=True)
    review_id = Column(UUID(as_uuid=True), ForeignKey("emquest_route_reviews.id"), nullable=False)
    import_id = Column(UUID(as_uuid=True), ForeignKey("emquest_output_imports.id"), nullable=False)
    topology_id = Column(UUID(as_uuid=True), ForeignKey("switch_topologies.id"), nullable=False)
    operating_mode = Column(String(100), nullable=False)
    chain_id = Column(String(500), nullable=False)
    frequency_mhz = Column(Float, nullable=False)
    idempotency_key = Column(UUID(as_uuid=True), nullable=False)
    request_payload = Column(JSON, nullable=False)
    record = Column(JSON, nullable=False)


class EmquestRouteSelection(Base):
    """EMQuest 导入来源的当前有效采用指针，按唯一作用域原子推进。"""

    __tablename__ = "emquest_route_selections"
    __table_args__ = (
        UniqueConstraint(
            "lab_profile_id",
            "topology_id",
            "operating_mode",
            "chain_id",
            "frequency_mhz",
            "reference_identity_digest",
            name="uq_emquest_selection_scope",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lab_profile_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False)
    topology_id = Column(UUID(as_uuid=True), ForeignKey("switch_topologies.id"), nullable=False)
    operating_mode = Column(String(100), nullable=False)
    chain_id = Column(String(500), nullable=False)
    frequency_mhz = Column(Float, nullable=False)
    reference_identity_digest = Column(String(64), nullable=False)
    adoption_id = Column(UUID(as_uuid=True), ForeignKey("emquest_route_adoptions.id"), nullable=False)
    version = Column(Integer, nullable=False)


class EmquestRouteRevocation(Base):
    """EMQuest 导入采用的不可变撤销记录；不修改原始采用或已冻结执行。"""

    __tablename__ = "emquest_route_revocations"
    __table_args__ = (
        UniqueConstraint("lab_profile_id", "adoption_id", name="uq_emquest_revoked_adoption"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    lab_profile_id = Column(UUID(as_uuid=True), ForeignKey("lab_profiles.id"), nullable=False)
    adoption_id = Column(UUID(as_uuid=True), ForeignKey("emquest_route_adoptions.id"), nullable=False)
    review_id = Column(UUID(as_uuid=True), ForeignKey("emquest_route_reviews.id"), nullable=False)
    record = Column(JSON, nullable=False)


@event.listens_for(EmquestRouteAdoption, "before_update")
@event.listens_for(EmquestRouteAdoption, "before_delete")
def _immutable_emquest_adoption(mapper, connection, target):
    raise ValueError("EMQuest 导入采用记录不可修改或删除；请追加新记录")


@event.listens_for(EmquestRouteRevocation, "before_update")
@event.listens_for(EmquestRouteRevocation, "before_delete")
def _immutable_emquest_revocation(mapper, connection, target):
    raise ValueError("EMQuest 导入撤销记录不可修改或删除；请保留审计原文")
