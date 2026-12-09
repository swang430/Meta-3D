"""新增 P1-108 外部信号源半自动校准会话表（只建新表，不改旧表）。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "d117a0bc0137"
down_revision = "c116a0bc0136"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("external_source_calibration_sessions"):
        return
    op.create_table(
        "external_source_calibration_sessions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("lab_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
        sa.Column("topology_id", UUID(as_uuid=True), sa.ForeignKey("switch_topologies.id"), nullable=False),
        sa.Column("topology_revision", sa.Integer(), nullable=False),
        sa.Column("operating_mode", sa.String(100), nullable=False),
        sa.Column("chain_id", sa.String(500), nullable=False),
        sa.Column("route_digest", sa.String(64), nullable=False),
        sa.Column("ce_port", sa.String(100), nullable=False),
        sa.Column("probe_id", sa.Integer(), nullable=False),
        sa.Column("polarization", sa.String(10), nullable=False),
        sa.Column("stage", sa.String(40), nullable=False),
        sa.Column("measurement_provenance", sa.String(32), nullable=False),
        sa.Column("session_payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("created_by", sa.String(200), nullable=True),
    )
    op.create_index(
        "ix_external_source_cal_sessions_lab_id",
        "external_source_calibration_sessions",
        ["lab_id"],
    )


def downgrade():
    op.drop_table("external_source_calibration_sessions")
