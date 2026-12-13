"""Confirmation of sensitive changes: when a session was confirmed, and single sign-on round trips for it.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12 23:55:00
"""

from collections.abc import Sequence

import sqlalchemy as sa

import backend.db.base
from alembic import op

revision: str = '0003'
down_revision: str | Sequence[str] | None = '0002'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _login_state(*purposes: str, with_session: bool) -> None:
  # created anew instead of altered: the rows live for minutes
  op.drop_table('oidc_login_state')
  session = [
    sa.Column('session_id', sa.Uuid(), nullable=True),
    sa.ForeignKeyConstraint(['session_id'], ['user_session.id'], name=op.f('fk_oidc_login_state_session_id_user_session'), ondelete='CASCADE'),
  ]
  op.create_table(
    'oidc_login_state',
    sa.Column('state_hash', sa.String(length=64), nullable=False),
    sa.Column('nonce', sa.String(length=128), nullable=False),
    sa.Column('code_verifier', sa.String(length=128), nullable=False),
    sa.Column('purpose', sa.Enum(*purposes, name='oidc_purpose', native_enum=False, create_constraint=True, length=32), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=True),
    sa.Column('expires_at', backend.db.base.UTCDateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['user.id'], name=op.f('fk_oidc_login_state_user_id_user'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('state_hash', name=op.f('pk_oidc_login_state')),
    *(session if with_session else []),
  )


def upgrade() -> None:
  """Apply this revision."""
  with op.batch_alter_table('user_session') as batch:
    batch.add_column(sa.Column('confirmed_at', backend.db.base.UTCDateTime(timezone=True), nullable=True))
  _login_state('login', 'link', 'confirm', with_session=True)


def downgrade() -> None:
  """Revert this revision."""
  _login_state('login', 'link', with_session=False)
  with op.batch_alter_table('user_session') as batch:
    batch.drop_column('confirmed_at')
