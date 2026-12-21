"""drop chatty

Revision ID: 084
Revises: 083
Create Date: 2026-12-21 16:10:00.000000

L'assistente Chatty (OpenAI) non e' piu' in uso e il codice e' stato tolto: la tabella
dei thread non e' dato di nessun cliente. Il downgrade la ricrea vuota.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '084'
down_revision: Union[str, None] = '083'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
  op.drop_table('chatty')


def downgrade() -> None:
  op.create_table(
    'chatty',
    sa.Column('thread_id', sa.String(), nullable=False),
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('user_id', sa.Integer(), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['user.id'], name='chatty_user_id_fkey', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
  )
  op.create_index('ix_chatty_user_id', 'chatty', ['user_id'])
