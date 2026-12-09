"""新增 EMQuest 历史输出校准导入、核对、采用与撤销表（不修改既有表）。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "c116a0bc0136"
down_revision = "b115a0bc0135"
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("emquest_output_imports"):
        op.create_table(
            "emquest_output_imports",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("lab_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
            sa.Column("batch_key", UUID(as_uuid=True), nullable=False),
            sa.Column("topology_id", UUID(as_uuid=True), sa.ForeignKey("switch_topologies.id"), nullable=False),
            sa.Column("topology_revision", sa.Integer(), nullable=False),
            sa.Column("operating_mode", sa.String(100), nullable=False),
            sa.Column("role", sa.String(40), nullable=False),
            sa.Column("filename", sa.String(500), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("polarization_hint", sa.String(10), nullable=True),
            sa.Column("measured_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("metadata_json", sa.JSON(), nullable=False),
            sa.Column("external_gain_json", sa.JSON(), nullable=True),
            sa.Column("raw", sa.LargeBinary(), nullable=False),
            sa.Column("imported_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("imported_by", sa.String(200), nullable=True),
        )
        op.create_index("ix_emquest_output_imports_lab_id", "emquest_output_imports", ["lab_id"])
        op.create_index("ix_emquest_output_imports_batch_key", "emquest_output_imports", ["batch_key"])
        op.create_index("ix_emquest_output_imports_sha256", "emquest_output_imports", ["sha256"])

    if not inspector.has_table("emquest_route_reviews"):
        op.create_table(
            "emquest_route_reviews",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("lab_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
            sa.Column("import_id", UUID(as_uuid=True), sa.ForeignKey("emquest_output_imports.id"), nullable=False),
            sa.Column("batch_key", UUID(as_uuid=True), nullable=False),
            sa.Column("topology_id", UUID(as_uuid=True), sa.ForeignKey("switch_topologies.id"), nullable=False),
            sa.Column("operating_mode", sa.String(100), nullable=False),
            sa.Column("chain_id", sa.String(500), nullable=False),
            sa.Column("route_digest", sa.String(64), nullable=False),
            sa.Column("ce_port", sa.String(100), nullable=False),
            sa.Column("probe_id", sa.Integer(), nullable=False),
            sa.Column("polarization", sa.String(10), nullable=False),
            sa.Column("file_port", sa.Integer(), nullable=False),
            sa.Column("frequency_mhz", sa.Float(), nullable=False),
            sa.Column("external_gain_db", sa.Float(), nullable=False),
            sa.Column("net_loss_db", sa.Float(), nullable=True),
            sa.Column("measured_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("status", sa.String(32), nullable=False),
            sa.Column("review_payload", sa.JSON(), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("reviewed_by", sa.String(200), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.UniqueConstraint(
                "lab_id",
                "topology_id",
                "operating_mode",
                "import_id",
                "chain_id",
                "frequency_mhz",
                name="uq_emquest_review_scope_import_chain_freq",
            ),
        )
        op.create_index("ix_emquest_route_reviews_lab_id", "emquest_route_reviews", ["lab_id"])
        op.create_index("ix_emquest_route_reviews_import_id", "emquest_route_reviews", ["import_id"])
        op.create_index("ix_emquest_route_reviews_batch_key", "emquest_route_reviews", ["batch_key"])

    if not inspector.has_table("emquest_route_adoptions"):
        op.create_table(
            "emquest_route_adoptions",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("lab_profile_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
            sa.Column("review_id", UUID(as_uuid=True), sa.ForeignKey("emquest_route_reviews.id"), nullable=False),
            sa.Column("import_id", UUID(as_uuid=True), sa.ForeignKey("emquest_output_imports.id"), nullable=False),
            sa.Column("topology_id", UUID(as_uuid=True), sa.ForeignKey("switch_topologies.id"), nullable=False),
            sa.Column("operating_mode", sa.String(100), nullable=False),
            sa.Column("chain_id", sa.String(500), nullable=False),
            sa.Column("frequency_mhz", sa.Float(), nullable=False),
            sa.Column("idempotency_key", UUID(as_uuid=True), nullable=False),
            sa.Column("request_payload", sa.JSON(), nullable=False),
            sa.Column("record", sa.JSON(), nullable=False),
            sa.UniqueConstraint(
                "lab_profile_id",
                "idempotency_key",
                name="uq_emquest_adoption_idempotency",
            ),
        )
        op.create_index("ix_emquest_route_adoptions_lab_profile_id", "emquest_route_adoptions", ["lab_profile_id"])

    if not inspector.has_table("emquest_route_selections"):
        op.create_table(
            "emquest_route_selections",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("lab_profile_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
            sa.Column("topology_id", UUID(as_uuid=True), sa.ForeignKey("switch_topologies.id"), nullable=False),
            sa.Column("operating_mode", sa.String(100), nullable=False),
            sa.Column("chain_id", sa.String(500), nullable=False),
            sa.Column("frequency_mhz", sa.Float(), nullable=False),
            sa.Column("reference_identity_digest", sa.String(64), nullable=False),
            sa.Column("adoption_id", UUID(as_uuid=True), sa.ForeignKey("emquest_route_adoptions.id"), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.UniqueConstraint(
                "lab_profile_id",
                "topology_id",
                "operating_mode",
                "chain_id",
                "frequency_mhz",
                "reference_identity_digest",
                name="uq_emquest_selection_scope",
            ),
        )

    if not inspector.has_table("emquest_route_revocations"):
        op.create_table(
            "emquest_route_revocations",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("lab_profile_id", UUID(as_uuid=True), sa.ForeignKey("lab_profiles.id"), nullable=False),
            sa.Column("adoption_id", UUID(as_uuid=True), sa.ForeignKey("emquest_route_adoptions.id"), nullable=False),
            sa.Column("review_id", UUID(as_uuid=True), sa.ForeignKey("emquest_route_reviews.id"), nullable=False),
            sa.Column("record", sa.JSON(), nullable=False),
            sa.UniqueConstraint(
                "lab_profile_id",
                "adoption_id",
                name="uq_emquest_revoked_adoption",
            ),
        )


def downgrade():
    for table in (
        "emquest_route_revocations",
        "emquest_route_selections",
        "emquest_route_adoptions",
        "emquest_route_reviews",
        "emquest_output_imports",
    ):
        op.drop_table(table)
