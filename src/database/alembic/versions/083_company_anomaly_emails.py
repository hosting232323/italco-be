"""company anomaly emails

Revision ID: 083
Revises: 080
Create Date: 2026-12-21 16:00:00.000000

Destinatari delle mail di anomalia per attivita': prima erano un indirizzo
Gmail fisso nel codice. Le attivita' esistenti lo conservano; quelle nuove
nascono senza e ricevono solo la mail del cliente dell'ordine.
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


def downgrade() -> None:
  op.drop_column('company', 'anomaly_emails')
