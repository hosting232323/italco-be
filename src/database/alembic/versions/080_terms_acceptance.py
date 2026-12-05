"""terms acceptance

Revision ID: 080
Revises: 079
Create Date: 2026-12-01 12:00:00.000000

Accettazione dei Termini d'uso da parte dell'admin di ogni attività, con
l'approvazione specifica delle clausole vessatorie (artt. 1341-1342 c.c.):
una riga per ogni accettazione, con utente, attività, versione dei termini e
data (created_at) e IP di chi ha accettato. Nessun backfill: le attività esistenti accettano al primo
accesso dell'admin.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '080'
down_revision: Union[str, None] = '079'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
  op.create_table(
    'terms_acceptance',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('company_id', sa.Integer(), nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('terms_version', sa.String(), nullable=False),
    sa.Column('ip', sa.String(), nullable=True),
    sa.Column('specific_clauses_approved', sa.Boolean(), server_default='true', nullable=False),
    sa.ForeignKeyConstraint(['company_id'], ['company.id']),
    sa.ForeignKeyConstraint(['user_id'], ['user.id']),
    sa.PrimaryKeyConstraint('id'),
  )
  op.create_index('ix_terms_acceptance_company_id', 'terms_acceptance', ['company_id'])


def downgrade() -> None:
  op.drop_index('ix_terms_acceptance_company_id', table_name='terms_acceptance')
  op.drop_table('terms_acceptance')
