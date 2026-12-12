"""Size and sender of objects, for the limits per owner.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12 23:10:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = '0002'
down_revision: str | Sequence[str] | None = '0001'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
  """Apply this revision."""
  with op.batch_alter_table('item') as batch:
    batch.add_column(sa.Column('size', sa.Integer(), nullable=False, server_default='0'))
    batch.add_column(sa.Column('sender_id', sa.Uuid(), nullable=True))
    batch.create_foreign_key(op.f('fk_item_sender_id_principal'), 'principal', ['sender_id'], ['id'], ondelete='SET NULL')
    batch.create_index('ix_item_sender', ['sender_id', 'created_at'])
  if op.get_bind().dialect.name == 'postgresql':
    op.execute('UPDATE item SET size = octet_length(data)')
  else:
    op.execute('UPDATE item SET size = length(CAST(data AS BLOB))')
  with op.batch_alter_table('item') as batch:
    batch.alter_column('size', server_default=None)


def downgrade() -> None:
  """Revert this revision."""
  with op.batch_alter_table('item') as batch:
    batch.drop_index('ix_item_sender')
    batch.drop_constraint(op.f('fk_item_sender_id_principal'), type_='foreignkey')
    batch.drop_column('sender_id')
    batch.drop_column('size')
