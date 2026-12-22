"""Which app version each phone runs (versionCode), so admins can remind out-of-date phones to update

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-22 16:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '0030'
down_revision = '0029'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('device_tokens', sa.Column('app_version', sa.Integer(), nullable=True))


def downgrade():
    op.drop_column('device_tokens', 'app_version')
