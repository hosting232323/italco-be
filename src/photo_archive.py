"""Archivio delle foto vecchie: dalla cartella prod a degli zip settimanali.

Le foto con `created_at` oltre PHOTO_ARCHIVE_DAYS escono da `photos` e finiscono
in `photo-archive`, una cartella accanto (dentro STATIC_FOLDER, quindi coperta
anche dal backup della cartella prod): uno zip per settimana, `YYYY-Www.zip`
(settimana ISO di `created_at`). Se lo zip della settimana c'e' gia' le foto si
aggiungono. Un file esce da `photos` solo dopo che lo zip e' stato riaperto,
controllato e la dimensione di ogni file combacia: se qualcosa non torna, non si
cancella niente.

Si lancia a mano sul server, sotto il lock del backup, cosi' non si sovrappone
al giro di `folder_backup` (container italco-be-jobs):

  docker exec <container> python -m src.photo_archive --dry-run
  docker exec <container> flock /tmp/italco-backup.lock python -m src.photo_archive

La riga Photo resta, con `archived_at`: le liste di foto di un ordine e i check
la ignorano. Per riavere una foto: estrarla dallo zip della sua settimana
(vedi README), rimetterla in `photos` e azzerare `archived_at`.
"""

import logging
import os
import threading
import time
import traceback
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from api.storage import get_full_path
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


def get_archive_folder():
  return get_full_path(STATIC_FOLDER, 'photo-archive')


def select_photos(session, cutoff):
  return session.query(Photo).filter(Photo.archived_at.is_(None), Photo.created_at < cutoff).order_by(Photo.id).all()


def photo_path(photo):
  return os.path.join(get_full_path(STATIC_FOLDER, 'photos'), photo.link.rsplit('/', 1)[-1])


def week_name(created_at):
  year, week, _ = created_at.isocalendar()
  return f'{year}-W{week:02d}'


def zip_files(zip_path, paths):
  # Aggiunge i file allo zip della settimana (lo crea se manca), poi lo riapre e
  # restituisce i percorsi che ci sono davvero, della stessa dimensione. Il nome
  # nello zip e' quello del file: sono unici nella cartella delle foto.
  os.makedirs(os.path.dirname(zip_path), exist_ok=True)
  with zipfile.ZipFile(zip_path, 'a', zipfile.ZIP_DEFLATED) as archive:
    stored = set(archive.namelist())
    for path in paths:
      if os.path.basename(path) not in stored:
        archive.write(path, os.path.basename(path))
  with zipfile.ZipFile(zip_path) as archive:
    if archive.testzip() is not None:
      return []
    sizes = {info.filename: info.file_size for info in archive.infolist()}
  return [path for path in paths if sizes.get(os.path.basename(path)) == os.path.getsize(path)]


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
    candidates = [(photo.id, photo_path(photo), week_name(photo.created_at)) for photo in photos]

  # Il tetto si applica ai file che ci sono: quelli gia' assenti dal disco (ce ne
  # sono di noti, missing_photos.txt) restano selezionati a ogni giro e, contati
  # prima, occuperebbero il tetto impedendo di archiviare le altre.
  on_disk = [candidate for candidate in candidates if os.path.isfile(candidate[1])]
  missing = len(candidates) - len(on_disk)
  present = on_disk[:PHOTO_ARCHIVE_MAX]
  size = sum(os.path.getsize(path) for _, path, _ in present)
  label = f"{len(present)} foto ({size / 1024 / 1024:.1f} MB), {missing} gia' assenti dal disco"

  if dry_run:
    send_telegram_message(f'**🗄️ Archivio foto (prova, niente toccato)**\n{label}')
    return f'prova: {label}'
  if not present:
    return f"niente da archiviare ({missing} gia' assenti dal disco)"

  by_week = defaultdict(list)
  for photo_id, path, week in present:
    by_week[week].append((photo_id, path))

  # Si cancella solo cio' che lo zip contiene, della stessa dimensione.
  verified = []
  for week, items in sorted(by_week.items()):
    zip_path = os.path.join(get_archive_folder(), f'{week}.zip')
    good = set(zip_files(zip_path, [path for _, path in items]))
    verified += [(photo_id, path) for photo_id, path in items if path in good]
  if len(verified) != len(present):
    raise RuntimeError(
      f'archivio foto: {len(present) - len(verified)} file su {len(present)} non tornano nello zip, '
      'non cancello niente'
    )

  if keep_files:
    # Il giro di collaudo: zippate e rilette, ma il disco e il database restano
    # come sono. Il giro dopo rifa la selezione: gli zip non duplicano cio' che hanno gia'.
    summary = f'{label}; zippate e verificate {len(verified)} in {len(by_week)} settimane, niente cancellato'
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

  summary = f'{label}; archiviate {len(verified)} in {len(by_week)} settimane, rimosse dal disco {removed}'
  send_telegram_message(f'**🗄️ Archivio foto**\n{summary}')
  return summary


if __name__ == '__main__':
  import argparse

  parser = argparse.ArgumentParser(description="Archivia le foto piu' vecchie di PHOTO_ARCHIVE_DAYS.")
  parser.add_argument('--dry-run', action='store_true', help="conta e basta, non zippa ne' cancella")
  parser.add_argument(
    '--keep-files',
    action='store_true',
    help="zippa e verifica, ma non cancella dal disco ne' segna archived_at",
  )
  arguments = parser.parse_args()
  logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
  set_database(DATABASE_URL)
  run_archive(arguments.dry_run, arguments.keep_files)
