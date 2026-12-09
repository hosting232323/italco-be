"""Test di src/photo_archive.py, l'archivio delle foto piu' vecchie di due anni."""

import os
import zipfile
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
OLDER = OLD - timedelta(days=21)
RECENT = datetime.now(timezone.utc) - timedelta(days=10)


@pytest.fixture
def photos_folder(monkeypatch, tmp_path):
  monkeypatch.setattr(photo_archive, 'STATIC_FOLDER', str(tmp_path))
  folder = get_full_path(str(tmp_path), 'photos')
  os.makedirs(folder)
  return folder


@pytest.fixture
def messages(monkeypatch):
  sent = []
  monkeypatch.setattr(photo_archive, 'send_telegram_message', sent.append)
  return sent


def create_photo(order, folder, name, created_at, content=b'jpeg'):
  path = os.path.join(folder, name)
  with open(path, 'wb') as file:
    file.write(content)
  return create(Photo, {'order_id': order.id, 'link': f'http://x/order/photos/{name}', 'created_at': created_at})


def archived_ids():
  with Session() as session:
    return {photo.id for photo in session.query(Photo).filter(Photo.archived_at.isnot(None)).all()}


def zip_contents():
  # Nome dello zip -> file che contiene.
  folder = photo_archive.get_archive_folder()
  if not os.path.isdir(folder):
    return {}
  return {name: sorted(zipfile.ZipFile(os.path.join(folder, name)).namelist()) for name in sorted(os.listdir(folder))}


def test_archives_old_photos_and_keeps_recent_ones(db, photos_folder, messages):
  order = create_order()
  old = create_photo(order, photos_folder, '1.jpg', OLD)
  recent = create_photo(order, photos_folder, '2.jpg', RECENT)

  photo_archive.archive_photos()

  assert list(zip_contents().values()) == [['1.jpg']]
  assert not os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert os.path.exists(os.path.join(photos_folder, '2.jpg'))
  assert archived_ids() == {old.id}
  assert [photo.id for photo in get_order_photos(order.id)] == [recent.id]


def test_one_zip_per_week_named_after_the_iso_week(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)
  create_photo(order, photos_folder, '2.jpg', OLD)
  create_photo(order, photos_folder, '3.jpg', OLDER)

  photo_archive.archive_photos()

  assert zip_contents() == {
    f'{photo_archive.week_name(OLDER)}.zip': ['3.jpg'],
    f'{photo_archive.week_name(OLD)}.zip': ['1.jpg', '2.jpg'],
  }


def test_adds_to_the_zip_of_a_week_already_archived(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)
  photo_archive.archive_photos()
  create_photo(order, photos_folder, '2.jpg', OLD)

  photo_archive.archive_photos()

  assert zip_contents() == {f'{photo_archive.week_name(OLD)}.zip': ['1.jpg', '2.jpg']}
  assert len(archived_ids()) == 2


def test_zipped_file_has_the_original_content(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD, content=b'contenuto')

  photo_archive.archive_photos()

  with zipfile.ZipFile(os.path.join(photo_archive.get_archive_folder(), f'{photo_archive.week_name(OLD)}.zip')) as zf:
    assert zf.read('1.jpg') == b'contenuto'


def test_dry_run_touches_nothing(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)

  photo_archive.archive_photos(dry_run=True)

  assert zip_contents() == {}
  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert archived_ids() == set()
  assert 'prova' in messages[0]


def test_keep_files_zips_and_verifies_without_deleting(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)

  photo_archive.archive_photos(keep_files=True)

  assert list(zip_contents().values()) == [['1.jpg']]
  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert archived_ids() == set()
  assert 'niente cancellato' in messages[0]


def test_keeps_everything_when_the_zip_is_incomplete(db, photos_folder, messages, monkeypatch):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)
  create_photo(order, photos_folder, '2.jpg', OLD)
  monkeypatch.setattr(photo_archive, 'zip_files', lambda zip_path, paths: paths[:1])

  with pytest.raises(RuntimeError, match='non cancello niente'):
    photo_archive.archive_photos()

  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
  assert os.path.exists(os.path.join(photos_folder, '2.jpg'))
  assert archived_ids() == set()


def test_zip_files_reports_a_size_mismatch(tmp_path):
  source = tmp_path / 'a.jpg'
  source.write_bytes(b'1234')
  zip_path = str(tmp_path / 'archive' / 'w.zip')
  assert photo_archive.zip_files(zip_path, [str(source)]) == [str(source)]

  # Il file originale cambia dopo lo zip: non combacia piu', non si puo' cancellare.
  source.write_bytes(b'12345678')
  assert photo_archive.zip_files(zip_path, [str(source)]) == []


def test_skips_photos_already_missing_from_disk(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', OLD)
  create(Photo, {'order_id': order.id, 'link': 'http://x/order/photos/gone.jpg', 'created_at': OLD})

  photo_archive.archive_photos()

  assert list(zip_contents().values()) == [['1.jpg']]
  assert len(archived_ids()) == 1


def test_caps_the_photos_per_run(db, photos_folder, messages, monkeypatch):
  monkeypatch.setattr(photo_archive, 'PHOTO_ARCHIVE_MAX', 2)
  order = create_order()
  for number in range(3):
    create_photo(order, photos_folder, f'{number}.jpg', OLD)

  photo_archive.archive_photos()

  assert len(archived_ids()) == 2


def test_missing_photos_do_not_use_up_the_cap(db, photos_folder, messages, monkeypatch):
  monkeypatch.setattr(photo_archive, 'PHOTO_ARCHIVE_MAX', 2)
  order = create_order()
  for number in range(3):
    create(Photo, {'order_id': order.id, 'link': f'http://x/order/photos/gone{number}.jpg', 'created_at': OLD})
  for number in range(3):
    create_photo(order, photos_folder, f'{number}.jpg', OLD)

  photo_archive.archive_photos()

  assert sum(len(names) for names in zip_contents().values()) == 2
  assert len(archived_ids()) == 2


def test_does_nothing_without_old_photos(db, photos_folder, messages):
  order = create_order()
  create_photo(order, photos_folder, '1.jpg', RECENT)

  photo_archive.archive_photos()

  assert zip_contents() == {}
  assert os.path.exists(os.path.join(photos_folder, '1.jpg'))
