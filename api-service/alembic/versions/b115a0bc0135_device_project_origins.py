"""独立保存设备工程对应的波形和实验室配置。"""
import sqlalchemy as sa
from alembic import op

revision = "b115a0bc0135"
down_revision = "a114a0bc0134"
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("device_project_origins"):
        op.create_table("device_project_origins",
                        sa.Column("configuration_key", sa.String(64), primary_key=True),
                        sa.Column("record", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("device_project_origins")
