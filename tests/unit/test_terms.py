"""Accettazione dei Termini d'uso: due spunte dell'admin, salvate con utente e versione."""

from datetime import date, timedelta

import pytest

from database_api import Session
from database_api.operations import create

from src.database.enum import UserRole
from src.database.schema import TermsAcceptance
from src.database import queries
from src.database.queries import TERMS_VERSION

from tests.unit.factories import auth_header, create_user


pytestmark = pytest.mark.real_terms


@pytest.fixture
def admin(db):
  return create_user(UserRole.ADMIN)


def accept(client, admin, **overrides):
  body = {'terms': True, 'specific_clauses': True, 'version': TERMS_VERSION, **overrides}
  return client.post('/terms', json=body, headers=auth_header(admin)).get_json()


def test_new_company_has_not_accepted(db, client, admin):
  body = client.get('/terms', headers=auth_header(admin)).get_json()

  assert body['version'] == TERMS_VERSION
  assert (body['accepted'], body['required']) == (False, True)
  assert body['effective_from'] == queries.TERMS_EFFECTIVE_DATE.isoformat()


def test_admin_accepts_and_the_acceptance_is_stored(db, client, admin):
  assert accept(client, admin)['accepted'] is True

  assert client.get('/terms', headers=auth_header(admin)).get_json()['accepted'] is True
  with Session() as session:
    row = session.query(TermsAcceptance).one()
    assert (row.user_id, row.company_id, row.terms_version) == (admin.id, db.id, TERMS_VERSION)
    assert row.ip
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


def status_of(response):
  body = response.get_json()
  return body.get('status') if isinstance(body, dict) else None


def test_the_admin_is_blocked_until_the_company_accepts(db, client, admin):
  assert status_of(client.get('/user', headers=auth_header(admin))) == 'terms_not_accepted'

  accept(client, admin)

  assert status_of(client.get('/user', headers=auth_header(admin))) != 'terms_not_accepted'


@pytest.mark.parametrize('role', [UserRole.OPERATOR, UserRole.DELIVERY])
def test_other_roles_keep_working_before_the_acceptance(db, client, role):
  user = create_user(role)

  assert status_of(client.get('/user', headers=auth_header(user))) != 'terms_not_accepted'


def test_an_acceptance_of_another_version_does_not_count(db, client, admin):
  create(TermsAcceptance, {'user_id': admin.id, 'terms_version': '2020-01-01', 'specific_clauses_approved': True})

  assert client.get('/terms', headers=auth_header(admin)).get_json()['accepted'] is False
  assert status_of(client.get('/user', headers=auth_header(admin))) == 'terms_not_accepted'


def test_an_old_acceptance_keeps_working_until_the_effective_date(db, client, admin, monkeypatch):
  create(TermsAcceptance, {'user_id': admin.id, 'terms_version': '2020-01-01', 'specific_clauses_approved': True})
  monkeypatch.setattr(queries, 'TERMS_EFFECTIVE_DATE', date.today() + timedelta(days=30))

  body = client.get('/terms', headers=auth_header(admin)).get_json()

  assert (body['accepted'], body['required']) == (False, False)
  assert status_of(client.get('/user', headers=auth_header(admin))) != 'terms_not_accepted'


def test_the_old_acceptance_stops_working_on_the_effective_date(db, client, admin, monkeypatch):
  create(TermsAcceptance, {'user_id': admin.id, 'terms_version': '2020-01-01', 'specific_clauses_approved': True})
  monkeypatch.setattr(queries, 'TERMS_EFFECTIVE_DATE', date.today())

  assert client.get('/terms', headers=auth_header(admin)).get_json()['required'] is True
  assert status_of(client.get('/user', headers=auth_header(admin))) == 'terms_not_accepted'


def test_a_company_that_never_accepted_is_blocked_even_before_the_date(db, client, admin, monkeypatch):
  monkeypatch.setattr(queries, 'TERMS_EFFECTIVE_DATE', date.today() + timedelta(days=30))

  assert status_of(client.get('/user', headers=auth_header(admin))) == 'terms_not_accepted'
