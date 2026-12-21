"""company anomaly emails, drop chatty

Revision ID: 083
Revises: 080
Create Date: 2026-12-21 16:00:00.000000

Destinatari delle mail di anomalia per attivita': prima erano un indirizzo
Gmail fisso nel codice. Le attivita' esistenti lo conservano; quelle nuove
nascono senza e ricevono solo la mail del cliente dell'ordine.

Toglie anche la tabella dei thread di Chatty (assistente OpenAI non piu' in
uso, codice rimosso): non e' dato di nessun cliente. Il downgrade la ricrea vuota.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '083'
down_revision: Union[str, None] = '080'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
  op.add_column('company', sa.Column('anomaly_emails', sa.JSON(), nullable=True))
  op.execute('UPDATE company SET anomaly_emails = \'["coppolagabriele973@gmail.com"]\'')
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
  op.drop_column('company', 'anomaly_emails')
