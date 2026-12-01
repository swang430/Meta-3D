"""保存实际换件生效时间和受影响通路。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "a114a0bc0134"
down_revision = "f113a0bc0133"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("calibration_replacements"):
        op.create_table("calibration_replacements",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("lab_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
            sa.Column("chamber_id", UUID(as_uuid=True), sa.ForeignKey("chamber_configurations.id"), nullable=False),
            sa.Column("topology_id", UUID(as_uuid=True), sa.ForeignKey("switch_topologies.id"), nullable=False),
            sa.Column("request", sa.JSON(), nullable=False),
            sa.Column("impact", sa.JSON(), nullable=False))
        op.create_index("ix_calibration_replacements_chamber_id", "calibration_replacements", ["chamber_id"])


def downgrade():
    op.drop_table("calibration_replacements")
