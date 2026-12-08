"""Record declined information requests without storing patient response contents."""
from alembic import op
import sqlalchemy as sa

revision = "0004_information_decisions"
down_revision = "0003_information_requests"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("information_recipients", sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("information_recipients", "declined_at")
