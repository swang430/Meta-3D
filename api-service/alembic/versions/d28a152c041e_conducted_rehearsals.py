"""独立保存传导端口模拟演练。"""
from alembic import op
import sqlalchemy as sa

from app.db.migration_helpers import table_exists

revision = "d28a152c041e"
down_revision = "d117a0bc0137"
branch_labels = None
depends_on = None


def upgrade():
    if not table_exists("vrt_conducted_rehearsals"):
        op.create_table(
            "vrt_conducted_rehearsals",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("lab_id", sa.Uuid(), nullable=False),
            sa.Column("idempotency_key", sa.Uuid(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("evidence", sa.JSON(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.UniqueConstraint("lab_id", "idempotency_key", name="uq_vrt_rehearsal_lab_key"),
        )


def downgrade():
    op.drop_table("vrt_conducted_rehearsals")
