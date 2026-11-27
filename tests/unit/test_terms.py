"""Accettazione dei Termini d'uso: due spunte dell'admin, salvate con utente e versione."""

import pytest

from database_api import Session

from src.database.enum import UserRole
from src.database.schema import TermsAcceptance
from src.end_points.terms import TERMS_VERSION

from tests.unit.factories import auth_header, create_user


@pytest.fixture
def admin(db):
  return create_user(UserRole.ADMIN)


def accept(client, admin, **overrides):
  body = {'terms': True, 'specific_clauses': True, 'version': TERMS_VERSION, **overrides}
  return client.post('/terms', json=body, headers=auth_header(admin)).get_json()


def test_new_company_has_not_accepted(db, client, admin):
  body = client.get('/terms', headers=auth_header(admin)).get_json()

  assert body == {'status': 'ok', 'version': TERMS_VERSION, 'accepted': False}


def test_admin_accepts_and_the_acceptance_is_stored(db, client, admin):
  assert accept(client, admin)['accepted'] is True

  assert client.get('/terms', headers=auth_header(admin)).get_json()['accepted'] is True
  with Session() as session:
    row = session.query(TermsAcceptance).one()
    assert (row.user_id, row.company_id, row.terms_version) == (admin.id, db.id, TERMS_VERSION)
    assert row.created_at is not None


@pytest.mark.parametrize('overrides', [{'terms': False}, {'specific_clauses': False}, {'specific_clauses': 'yes'}])
def test_both_checkboxes_are_required(db, client, admin, overrides):
  assert accept(client, admin, **overrides)['status'] == 'ko'

  assert client.get('/terms', headers=auth_header(admin)).get_json()['accepted'] is False


def test_an_outdated_version_is_refused(db, client, admin):
  assert accept(client, admin, version='2020-01-01')['status'] == 'ko'


def test_only_the_admin_can_accept(db, client):
  delivery = create_user(UserRole.DELIVERY)

  assert client.post('/terms', json={}, headers=auth_header(delivery)).status_code == 403
  assert client.get('/terms', headers=auth_header(delivery)).status_code == 403
