"""Store administrator-approved hospital certificate identities."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0005_hospital_certificates"
down_revision = "0004_information_decisions"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("hospitals", sa.Column("name", sa.String(200)))
    op.add_column("hospitals", sa.Column("registered_at", sa.DateTime(timezone=True)))
    op.add_column("hospitals", sa.Column("approved_at", sa.DateTime(timezone=True)))
    op.create_table("hospital_certificates",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("hospital_id", sa.String(120), sa.ForeignKey("hospitals.id"), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False, unique=True),
        sa.Column("serial_number", sa.String(80), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False))
    op.create_index("ix_hospital_certificates_hospital_id", "hospital_certificates", ["hospital_id"])


def downgrade():
    op.drop_table("hospital_certificates")
    for name in ("approved_at", "registered_at", "name"):
        op.drop_column("hospitals", name)
