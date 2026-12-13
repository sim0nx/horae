"""Audit of DAV writes: the hourly activity counter and the daily message counter.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

import backend.db.base
from alembic import op

revision: str = '0004'
down_revision: str | Sequence[str] | None = '0003'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
  """Apply this revision."""
  op.create_table(
    'dav_activity',
    sa.Column('actor_id', sa.Uuid(), nullable=False),
    sa.Column('collection_id', sa.Uuid(), nullable=False),
    sa.Column('hour', backend.db.base.UTCDateTime(timezone=True), nullable=False),
    sa.Column('operation', sa.String(length=8), nullable=False),
    sa.Column('count', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['collection_id'], ['collection.id'], name=op.f('fk_dav_activity_collection_id_collection'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('actor_id', 'collection_id', 'hour', 'operation', name=op.f('pk_dav_activity')),
  )
  op.create_index('ix_dav_activity_collection_hour', 'dav_activity', ['collection_id', 'hour'])
  op.create_table(
    'message_count',
    sa.Column('sender_id', sa.Uuid(), nullable=False),
    sa.Column('recipient_id', sa.Uuid(), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('count', sa.Integer(), nullable=False),
    sa.ForeignKeyConstraint(['sender_id'], ['principal.id'], name=op.f('fk_message_count_sender_id_principal'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['recipient_id'], ['principal.id'], name=op.f('fk_message_count_recipient_id_principal'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('sender_id', 'recipient_id', 'day', name=op.f('pk_message_count')),
  )


def downgrade() -> None:
  """Revert this revision."""
  op.drop_table('message_count')
  op.drop_index('ix_dav_activity_collection_hour', table_name='dav_activity')
  op.drop_table('dav_activity')
