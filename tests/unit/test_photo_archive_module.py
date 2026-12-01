"""Test di src/photo_archive.py, l'archivio delle foto piu' vecchie di due anni."""

import os
from datetime import datetime, timedelta, timezone

import pytest
from api.storage import get_full_path
from database_api import Session
from database_api.operations import create

from src import photo_archive
from src.database.schema import Photo
from src.end_points.orders.queries import get_order_photos

from tests.unit.factories import create_order


OLD = datetime.now(timezone.utc) - timedelta(days=800)
RECENT = datetime.now(timezone.utc) - timedelta(days=10)


@pytest.fixture
def photos_folder(monkeypatch, tmp_path):
  monkeypatch.setattr(photo_archive, 'STATIC_FOLDER', str(tmp_path))
  folder = get_full_path(str(tmp_path), 'photos')
  os.makedirs(folder)
  return folder


@pytest.fixture
def restic(monkeypatch):
  # Un repository finto: lo snapshot ricorda percorso e dimensione di cio' che riceve.
  state = {'backed_up': [], 'snapshot': {}, 'messages': []}

  def backup_files(paths, tag, env):
    state['backed_up'] = list(paths)
    state['snapshot'] = {path: os.path.getsize(path) for path in paths}

  monkeypatch.setattr(photo_archive, 'set_backup_env', lambda: {})
  monkeypatch.setattr(photo_archive, 'prepare_repository', lambda env: None)
  monkeypatch.setattr(photo_archive, 'backup_files', backup_files)
  monkeypatch.setattr(photo_archive, 'list_snapshot', lambda tag, env: state['snapshot'])
  monkeypatch.setattr(photo_archive, 'send_telegram_message', state['messages'].append)
  return state


def create_photo(order, folder, name, created_at, content=b'jpeg'):
  path = os.path.join(folder, name)
  with open(path, 'wb') as file:
    file.write(content)
  return create(Photo, {'order_id': order.id, 'link': f'http://x/order/photos/{name}', 'created_at': created_at})


def archived_ids():
  with Session() as session:
    return {photo.id for photo in session.query(Photo).filter(Photo.archived_at.isnot(None)).all()}


def test_archives_old_photos_and_keeps_recent_ones(db, photos_folder, restic):
  order = create_order()
  old = create_photo(order, photos_folder, '1.jpg', OLD)
  recent = create_photo(order, photos_folder, '2.jpg', RECENT)

  photo_archive.archive_photos()

  assert restic['backed_up'] == [os.path.join(photos_folder, '1.jpg')]
  assert not os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert os.path.exists(os.path.join(photos_folder, '2.jpg'))
  assert archived_ids() == {old.id}
  assert [photo.id for photo in get_order_photos(order.id)] == [recent.id]


def test_dry_run_touches_nothing(db, photos_folder, restic):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)

  photo_archive.archive_photos(dry_run=True)

  assert restic['backed_up'] == []
  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert archived_ids() == set()
  assert 'prova' in restic['messages'][0]


def test_keep_files_copies_and_verifies_without_deleting(db, photos_folder, restic):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)

  photo_archive.archive_photos(keep_files=True)

  assert restic['backed_up'] == [os.path.join(photos_folder, '1.jpg')]
  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert archived_ids() == set()
  assert 'niente cancellato' in restic['messages'][0]


def test_keeps_everything_when_the_snapshot_is_incomplete(db, photos_folder, restic, monkeypatch):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)
  create_photo(order, photos_folder, '2.jpg', OLD)
  monkeypatch.setattr(photo_archive, 'list_snapshot', lambda tag, env: {os.path.join(photos_folder, '1.jpg'): 4})

  with pytest.raises(RuntimeError, match='non cancello niente'):
    photo_archive.archive_photos()

  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert os.path.exists(os.path.join(photos_folder, '2.jpg'))
  assert archived_ids() == set()


def test_keeps_everything_when_a_size_does_not_match(db, photos_folder, restic, monkeypatch):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD, content=b'1234')
  monkeypatch.setattr(photo_archive, 'list_snapshot', lambda tag, env: {os.path.join(photos_folder, '1.jpg'): 2})

  with pytest.raises(RuntimeError):
    photo_archive.archive_photos()

  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert archived_ids() == set()


def test_skips_photos_already_missing_from_disk(db, photos_folder, restic):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)
  create(Photo, {'order_id': order.id, 'link': 'http://x/order/photos/gone.jpg', 'created_at': OLD})

  photo_archive.archive_photos()

  assert restic['backed_up'] == [os.path.join(photos_folder, '1.jpg')]
  assert len(archived_ids()) == 1


def test_caps_the_photos_per_run(db, photos_folder, restic, monkeypatch):
  monkeypatch.setattr(photo_archive, 'PHOTO_ARCHIVE_MAX', 2)
  order = create_order()
  for number in range(3):
    create_photo(order, photos_folder, f'{number}.jpg', OLD)

  photo_archive.archive_photos()

  assert len(archived_ids()) == 2


def test_missing_photos_do_not_use_up_the_cap(db, photos_folder, restic, monkeypatch):
  monkeypatch.setattr(photo_archive, 'PHOTO_ARCHIVE_MAX', 2)
  order = create_order()
  for number in range(3):
    create(Photo, {'order_id': order.id, 'link': f'http://x/order/photos/gone{number}.jpg', 'created_at': OLD})
  for number in range(3):
    create_photo(order, photos_folder, f'{number}.jpg', OLD)

  photo_archive.archive_photos()

  assert len(restic['backed_up']) == 2
  assert len(archived_ids()) == 2


def test_does_nothing_without_old_photos(db, photos_folder, restic):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', RECENT)

  photo_archive.archive_photos()

  assert restic['backed_up'] == []
  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
