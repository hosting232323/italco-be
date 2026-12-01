"""photo.archived_at

Revision ID: 080
Revises: 079
Create Date: 2026-12-01 10:00:00.000000

Le foto piu' vecchie di PHOTO_ARCHIVE_DAYS vengono spostate da STATIC_FOLDER a
un repository restic a parte (src/photo_archive.py). La riga resta, con la data
di archiviazione: le liste di foto di un ordine e i check ignorano quelle
archiviate, perche' il file non c'e' piu' su disco.

"""

from typing import Sequence, Union

from alembic import op


revision: str = '080'
down_revision: Union[str, None] = '079'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
  op.execute('ALTER TABLE photo ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP WITH TIME ZONE')


def downgrade() -> None:
  op.execute('ALTER TABLE photo DROP COLUMN IF EXISTS archived_at')
