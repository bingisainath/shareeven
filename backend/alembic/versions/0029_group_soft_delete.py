"""Deleted groups: kept read-only for their members, and restorable by an admin for a while

Revision ID: 0029
Revises: 0028
Create Date: 2026-11-11 12:00:00
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = '0029'
down_revision = '0028'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('conversations', sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('conversations', sa.Column(
        'deleted_by', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True,
    ))


def downgrade():
    op.drop_column('conversations', 'deleted_by')
    op.drop_column('conversations', 'deleted_at')
