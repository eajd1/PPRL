"""Hospital information request queue."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003_information_requests"
down_revision = "0002_record_transport"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table("information_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("requester_site", sa.String(120), sa.ForeignKey("hospitals.id"), nullable=False, index=True),
        sa.Column("requester_patient_id", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_table("information_recipients",
        sa.Column("request_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("information_requests.id"), primary_key=True),
        sa.Column("site_id", sa.String(120), sa.ForeignKey("hospitals.id"), primary_key=True),
        sa.Column("local_patient_id", sa.String(200), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True)))

def downgrade():
    op.drop_table("information_recipients")
    op.drop_table("information_requests")
