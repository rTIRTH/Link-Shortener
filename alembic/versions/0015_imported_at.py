"""remember which CSV import made a link (for the "Last import" filter)

Revision ID: 0015
Revises: 0014
Create Date: 2026-11-29 09:00:00.000000
"""
from alembic import op
import sqlalchemy as sa


revision = '0015'
down_revision = '0014'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every existing link was not imported (or we cannot tell), so it stays empty.
    op.add_column('links', sa.Column('imported_at', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('links', 'imported_at')
