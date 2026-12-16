"""Record administrator registry changes without storing credentials."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0006_registry_audit"
down_revision = "0005_hospital_certificates"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("registry_audit_events",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("hospital_id", sa.String(120), sa.ForeignKey("hospitals.id"), nullable=False),
        sa.Column("certificate_id", UUID(as_uuid=True), sa.ForeignKey("hospital_certificates.id")),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(40), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_registry_audit_events_hospital_id", "registry_audit_events", ["hospital_id"])


def downgrade():
    op.drop_table("registry_audit_events")
