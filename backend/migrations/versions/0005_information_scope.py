"""Keep the requested personal and clinical field names with each request."""
from alembic import op
import sqlalchemy as sa

revision = '0005_information_scope'
down_revision = '0004_information_decisions'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('information_requests', sa.Column('requested_details', sa.JSON(), nullable=True))


def downgrade():
    op.drop_column('information_requests', 'requested_details')
