"""Archivio delle foto vecchie: dalla cartella prod a un repository restic a parte.

Si lancia a mano sul server, sotto il lock del backup, cosi' non si sovrappone
al giro di `folder_backup` (container italco-be-jobs):

  docker exec <container> python -m src.photo_archive --dry-run
  docker exec <container> flock /tmp/italco-backup.lock python -m src.photo_archive

Le foto con `created_at` oltre PHOTO_ARCHIVE_DAYS finiscono in
<BACKUP_FOLDER>/photo-archive: un repository restic cifrato come gli altri
(stessa RESTIC_PASSWORD), ma senza `forget`, quindi senza scadenza. Un file
esce da STATIC_FOLDER solo dopo che il suo snapshot e' stato riletto e la
dimensione combacia: se qualcosa non torna, non si cancella niente.

La riga Photo resta, con `archived_at`: le liste di foto di un ordine e i check
la ignorano. Per riavere una foto: `restic -r <repo> restore latest --target
<cartella> --include <percorso>` (vedi README).
"""

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone

from api.settings import BACKUP_FOLDER, BACKUP_SSH_CONFIG, SERVER_NAME
from api.storage import get_full_path
from api.storage.utils import set_backup_env
from api.telegram import send_telegram_error, send_telegram_message
from database_api import Session, set_database
from . import DATABASE_URL, STATIC_FOLDER
from .backup import wait_for_threads
from .database.schema import Photo


logger = logging.getLogger(__name__)

# Due anni, in giorni: nessuna dipendenza per contare i mesi.
PHOTO_ARCHIVE_DAYS = int(os.environ.get('PHOTO_ARCHIVE_DAYS', 730))
# Tetto di foto per giro: se la query ne trova di piu' il resto aspetta il giro
# dopo. Limita il danno di un errore di data e tiene brevi le copie.
PHOTO_ARCHIVE_MAX = int(os.environ.get('PHOTO_ARCHIVE_MAX', 500))


def get_repository():
  return f'sftp:{BACKUP_SSH_CONFIG}:{os.path.join(BACKUP_FOLDER, "photo-archive")}'


def restic(*args, env):
  return subprocess.run(
    ['restic', '-r', get_repository(), *args],
    env=env,
    check=True,
    capture_output=True,
    text=True,
  )


def prepare_repository(env):
  if subprocess.run(['restic', '-r', get_repository(), 'cat', 'config'], env=env, capture_output=True).returncode:
    restic('init', env=env)
  # Un lock rimasto da un giro interrotto: come fa folder_backup.
  subprocess.run(['restic', '-r', get_repository(), 'unlock', '--remove-all'], env=env, capture_output=True)


def select_photos(session, cutoff):
  return session.query(Photo).filter(Photo.archived_at.is_(None), Photo.created_at < cutoff).order_by(Photo.id).all()


def photo_path(photo):
  return os.path.join(get_full_path(STATIC_FOLDER, 'photos'), photo.link.rsplit('/', 1)[-1])


def backup_files(paths, tag, env):
  with tempfile.NamedTemporaryFile('w', suffix='.txt', delete=False) as listing:
    listing.write('\n'.join(paths))
  try:
    restic('backup', '--files-from', listing.name, '--host', SERVER_NAME, '--tag', tag, env=env)
  finally:
    os.remove(listing.name)


def list_snapshot(tag, env):
  # Percorso -> dimensione dei file dello snapshot appena fatto.
  output = restic('ls', 'latest', '--host', SERVER_NAME, '--tag', tag, '--json', env=env).stdout
  files = {}
  for line in output.splitlines():
    node = json.loads(line)
    if node.get('struct_type') == 'node' and node.get('type') == 'file':
      files[node['path']] = node['size']
  return files


def run_archive(dry_run=False, keep_files=False):
  started_at = time.monotonic()
  before = set(threading.enumerate())
  try:
    summary = archive_photos(dry_run, keep_files)
  except Exception:
    send_telegram_error(traceback.format_exc(), endpoint=False)
    raise
  finally:
    wait_for_threads(before)
  logger.info('photo archive: %s in %ds', summary, round(time.monotonic() - started_at))


def archive_photos(dry_run=False, keep_files=False):
  cutoff = datetime.now(timezone.utc) - timedelta(days=PHOTO_ARCHIVE_DAYS)
  with Session() as session:
    photos = select_photos(session, cutoff)
    candidates = [(photo.id, photo_path(photo)) for photo in photos]

  # Il tetto si applica ai file che ci sono: quelli gia' assenti dal disco (ce ne
  # sono di noti, missing_photos.txt) restano selezionati a ogni giro e, contati
  # prima, occuperebbero il tetto impedendo di archiviare le altre.
  on_disk = [(photo_id, path) for photo_id, path in candidates if os.path.isfile(path)]
  missing = len(candidates) - len(on_disk)
  present = on_disk[:PHOTO_ARCHIVE_MAX]
  size = sum(os.path.getsize(path) for _, path in present)
  label = f"{len(present)} foto ({size / 1024 / 1024:.1f} MB), {missing} gia' assenti dal disco"

  if dry_run:
    send_telegram_message(f'**🗄️ Archivio foto (prova, niente toccato)**\n{label}')
    return f'prova: {label}'
  if not present:
    return f"niente da archiviare ({missing} gia' assenti dal disco)"

  env = set_backup_env()
  tag = f'photo-archive-{datetime.now(timezone.utc):%Y%m%d%H%M%S}'
  prepare_repository(env)
  backup_files([path for _, path in present], tag, env)

  # Si cancella solo cio' che lo snapshot contiene, della stessa dimensione.
  stored = list_snapshot(tag, env)
  verified = [(photo_id, path) for photo_id, path in present if stored.get(path) == os.path.getsize(path)]
  if len(verified) != len(present):
    raise RuntimeError(
      f'archivio {tag}: {len(present) - len(verified)} file su {len(present)} non tornano nello snapshot, '
      'non cancello niente'
    )

  if keep_files:
    # Il giro di collaudo: copiato e riletto, ma il disco e il database restano
    # come sono. Il giro dopo rifa la selezione: restic non ricopia cio' che ha gia'.
    summary = f'{label}; copiate e verificate {len(verified)}, niente cancellato, snapshot {tag}'
    send_telegram_message(f'**🗄️ Archivio foto (copia di prova, niente cancellato)**\n{summary}')
    return summary

  # Prima la data nel database, poi i file: se la cancellazione si interrompe
  # restano file in piu' su disco (li vede il check), mai foto perse.
  with Session() as session:
    session.query(Photo).filter(Photo.id.in_([photo_id for photo_id, _ in verified])).update(
      {Photo.archived_at: datetime.now(timezone.utc)}, synchronize_session=False
    )
    session.commit()
  removed = 0
  for _, path in verified:
    try:
      os.remove(path)
      removed += 1
    except OSError:
      logger.exception('photo archive: non riesco a cancellare %s', path)

  summary = f'{label}; archiviate {len(verified)}, rimosse dal disco {removed}, snapshot {tag}'
  send_telegram_message(f'**🗄️ Archivio foto**\n{summary}')
  return summary


if __name__ == '__main__':
  import argparse

  parser = argparse.ArgumentParser(description="Archivia le foto piu' vecchie di PHOTO_ARCHIVE_DAYS.")
  parser.add_argument('--dry-run', action='store_true', help="conta e basta, non copia ne' cancella")
  parser.add_argument(
    '--keep-files',
    action='store_true',
    help="copia nel repository e verifica, ma non cancella dal disco ne' segna archived_at",
  )
  arguments = parser.parse_args()
  logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
  set_database(DATABASE_URL)
  run_archive(arguments.dry_run, arguments.keep_files)
