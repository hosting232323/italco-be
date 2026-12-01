# ruff: noqa: T201
"""Collaudo dei comandi restic di src/photo_archive.py, con file finti.

Non tocca ne' il database ne' le foto vere: crea in una cartella temporanea
dei JPG finti e un repository restic, e prova le funzioni vere del modulo
(prepare_repository, backup_files, list_snapshot) e il confronto che decide
se un file si puo' cancellare. Esce con codice 1 se qualcosa non torna.

Sul server, nel container del test (restic e' nell'immagine). Lanciato per
percorso, Python non ha /app nel path: serve PYTHONPATH.

  docker exec -e PYTHONPATH=/app <container> python scripts/check_photo_archive.py

Senza opzioni il repository e' locale al container. Con --sftp e' un
repository di prova, <BACKUP_FOLDER>/photo-archive-collaudo, sulla macchina di
backup: prova accesso SFTP, chiavi e permessi come in produzione, senza toccare
il vero photo-archive. Va tolto a mano a fine prova.

Il container dell'API non monta le chiavi SSH (solo italco-be-jobs lo fa): per
--sftp si usa un container usa e getta con le variabili del container e le
chiavi, e il file con le variabili (segreti) si cancella subito dopo:

  docker exec <container> env > /tmp/envtest && chmod 600 /tmp/envtest
  docker run --rm --env-file /tmp/envtest -e PYTHONPATH=/app \\
    -v /opt/docker-ssh:/root/.ssh:ro --network web <immagine> \\
    python scripts/check_photo_archive.py --sftp
  rm -f /tmp/envtest

Ogni comando ha un timeout (RESTIC_TIMEOUT, 120 s): senza chiavi SSH restic
resterebbe in attesa di una password che nessuno puo' dare.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile

from api.settings import BACKUP_FOLDER, BACKUP_SSH_CONFIG
from api.storage.utils import set_backup_env

from src import photo_archive


failures = []

RESTIC_TIMEOUT = 120


def run_with_timeout(original):
  def run(*args, **kwargs):
    kwargs.setdefault('timeout', RESTIC_TIMEOUT)
    return original(*args, **kwargs)

  return run


subprocess.run = run_with_timeout(subprocess.run)


def check(name, condition):
  print(f'{"PASS" if condition else "FAIL"}  {name}')
  if not condition:
    failures.append(name)


def sha256(path):
  with open(path, 'rb') as file:
    return hashlib.sha256(file.read()).hexdigest()


def make_photos(folder, names):
  os.makedirs(folder, exist_ok=True)
  paths = []
  for number, name in enumerate(names):
    path = os.path.join(folder, name)
    with open(path, 'wb') as file:
      file.write(os.urandom(2000 + number * 137))
    paths.append(path)
  return paths


def verified(paths, stored):
  # Lo stesso confronto di archive_photos: solo cio' che lo snapshot ha, della stessa dimensione.
  return [path for path in paths if stored.get(path) == os.path.getsize(path)]


def main(use_sftp):
  work = tempfile.mkdtemp(prefix='check-photo-archive-')
  try:
    if use_sftp:
      if not BACKUP_FOLDER or not BACKUP_SSH_CONFIG:
        print('--sftp: BACKUP_FOLDER o BACKUP_SSH_CONFIG non configurate in questo container')
        return 1
      env = set_backup_env()
      repository = f'sftp:{BACKUP_SSH_CONFIG}:{os.path.join(BACKUP_FOLDER, "photo-archive-collaudo")}'
    else:
      env = {**os.environ, 'RESTIC_PASSWORD': 'collaudo'}
      repository = os.path.join(work, 'repository')
    photo_archive.get_repository = lambda: repository
    photo_archive.SERVER_NAME = 'collaudo'
    print(f'repository: {repository}\n')

    photos = os.path.join(work, 'static', 'prod', 'photos')
    first = make_photos(photos, [f'{number}.jpg' for number in range(1, 11)])

    photo_archive.prepare_repository(env)
    check('il repository si crea e si riapre (init, cat config, unlock)', True)
    photo_archive.prepare_repository(env)
    check("prepare_repository e' ripetibile su un repository gia' esistente", True)

    # Percorso felice.
    photo_archive.backup_files(first, 'collaudo-1', env)
    stored = photo_archive.list_snapshot('collaudo-1', env)
    check('lo snapshot contiene tutti i 10 file', set(stored) == set(first))
    check(
      'le dimensioni dello snapshot coincidono coi file', all(stored[path] == os.path.getsize(path) for path in first)
    )
    check('tutti i file risultano verificati', verified(first, stored) == first)

    # Casi che devono fermare la cancellazione.
    with open(first[0], 'ab') as file:
      file.write(b'modificato dopo il backup')
    check("un file cambiato dopo il backup non e' verificato", first[0] not in verified(first, stored))
    with open(first[0], 'r+b') as file:
      file.truncate(stored[first[0]])

    short = {path: size for path, size in stored.items() if path != first[1]}
    check("un file assente dallo snapshot non e' verificato", first[1] not in verified(first, short))

    # Un secondo giro nello stesso repository: il tag deve isolare lo snapshot giusto.
    second = make_photos(photos, ['11.jpg', '12.jpg', '13.jpg'])
    photo_archive.backup_files(second, 'collaudo-2', env)
    stored_second = photo_archive.list_snapshot('collaudo-2', env)
    check('il secondo giro vede solo i suoi 3 file', set(stored_second) == set(second))
    check(
      'il primo giro resta leggibile col suo tag', set(photo_archive.list_snapshot('collaudo-1', env)) == set(first)
    )

    # Ripristino: la prova che conta, i byte devono essere identici.
    originals = {path: sha256(path) for path in first + second}
    target = os.path.join(work, 'restore')
    subprocess.run(
      [
        'restic',
        '-r',
        repository,
        'restore',
        'latest',
        '--host',
        'collaudo',
        '--tag',
        'collaudo-1',
        '--target',
        target,
      ],
      env=env,
      check=True,
      capture_output=True,
    )
    restored = {path: os.path.join(target, path.lstrip(os.sep)) for path in first}
    check('tutti i file del primo giro tornano dal ripristino', all(os.path.isfile(path) for path in restored.values()))
    check(
      'i file ripristinati sono identici agli originali (SHA-256)',
      all(sha256(restored[path]) == originals[path] for path in first if os.path.isfile(restored[path])),
    )

    if use_sftp:
      print(f'\nRepository di prova da togliere a mano sulla macchina di backup: {repository}')
  finally:
    shutil.rmtree(work, ignore_errors=True)

  print(f'\n{len(failures)} controlli falliti' if failures else '\nTutti i controlli passati')
  return 1 if failures else 0


if __name__ == '__main__':
  sys.exit(main('--sftp' in sys.argv))
