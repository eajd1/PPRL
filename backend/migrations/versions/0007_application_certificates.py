"""Store public application certificates separately from mTLS credentials."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0007_application_certificates"
down_revision = "0006_registry_audit"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("application_certificates",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("hospital_id", sa.String(120), sa.ForeignKey("hospitals.id"), nullable=False),
        sa.Column("purpose", sa.String(20), nullable=False),
        sa.Column("certificate_pem", sa.Text, nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("serial_number", sa.String(80), nullable=False),
        sa.Column("issuer", sa.Text, nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("is_current", sa.Boolean, nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_application_certificates_hospital_id", "application_certificates", ["hospital_id"])
    op.add_column("registry_audit_events", sa.Column("application_certificate_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_registry_audit_application_cert", "registry_audit_events", "application_certificates",
                          ["application_certificate_id"], ["id"])


def downgrade():
    op.drop_constraint("fk_registry_audit_application_cert", "registry_audit_events", type_="foreignkey")
    op.drop_column("registry_audit_events", "application_certificate_id")
    op.drop_table("application_certificates")
