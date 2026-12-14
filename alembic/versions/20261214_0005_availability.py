"""Calendar availability of inboxes, the answer of rooms outside their hours, mail waiting to be sent.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

import backend.db.base
from alembic import op

revision: str = '0005'
down_revision: str | Sequence[str] | None = '0004'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
  """Apply this revision."""
  with op.batch_alter_table('collection') as batch:
    batch.add_column(sa.Column('availability', sa.Text(), nullable=True))
  with op.batch_alter_table('principal') as batch:
    batch.add_column(
      sa.Column(
        'outside_hours',
        sa.Enum('accept', 'ask', 'decline', name='outside_hours', native_enum=False, create_constraint=True, length=32),
        nullable=False,
        server_default='ask',
      )
    )
  op.create_table(
    'mail_outbox',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('recipient', sa.String(length=320), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('created_at', backend.db.base.UTCDateTime(timezone=True), nullable=False),
    sa.Column('next_attempt_at', backend.db.base.UTCDateTime(timezone=True), nullable=True),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('sent_at', backend.db.base.UTCDateTime(timezone=True), nullable=True),
    sa.Column('failed_at', backend.db.base.UTCDateTime(timezone=True), nullable=True),
    sa.Column('note', sa.String(length=500), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_mail_outbox')),
  )
  op.create_index('ix_mail_outbox_due', 'mail_outbox', ['next_attempt_at'])


def downgrade() -> None:
  """Revert this revision."""
  op.drop_index('ix_mail_outbox_due', table_name='mail_outbox')
  op.drop_table('mail_outbox')
  with op.batch_alter_table('principal') as batch:
    batch.drop_constraint(op.f('ck_principal_outside_hours'), type_='check')
    batch.drop_column('outside_hours')
  with op.batch_alter_table('collection') as batch:
    batch.drop_column('availability')
