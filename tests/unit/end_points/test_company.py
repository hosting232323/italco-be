"""Endpoint company: dati legali stampati nei PDF e logo aziendale.

legal_name/vat_number/address/city sono sempre obbligatori in creazione;
rae_registration lo diventa solo con il modulo RAEE acceso. tax_code e logo
restano opzionali. In modifica la validazione tocca solo i campi che arrivano,
così un rename non deve rispedire l'anagrafica intera.

Il modulo RAEE (rae=true) richiede rae_registration compilato e almeno un
RaeDisposalPlace: si prova in test_rae_module.py, insieme al resto del
comportamento del flag.
"""

import os
import json
from datetime import time
from io import BytesIO

from api.storage import get_full_path
from database_api.operations import get_by_id

from src import STATIC_FOLDER
from src.database.schema import Company
from src.end_points.company import LOGO_SUBFOLDER

from tests.unit.factories import auth_header, create_company, create_super_admin


FAKE_PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 32

BASE_LEGAL = {
  'legal_name': 'Attività SRL',
  'vat_number': '11122233344',
  'address': 'Via Test 1',
  'city': 'Bari (BA)',
}


def _fake_upload(monkeypatch):
  from api.storage import session as storage_module

  monkeypatch.setattr(storage_module, 'upload_file', lambda content, filename, folder, **kwargs: f'/fake/{filename}')


def _create_payload(**overrides):
  return {
    'name': 'Nuova',
    'admin_nickname': 'admin-nuova',
    'admin_password': 'pw',
    **BASE_LEGAL,
    **overrides,
  }


def test_create_company_requires_legal_name(db, client):
  super_admin = create_super_admin()
  payload = _create_payload()
  payload.pop('legal_name')

  body = client.post('/company', json=payload, headers=auth_header(super_admin)).get_json()

  assert body['status'] == 'ko'
  assert 'Ragione sociale' in body['message']


def test_create_company_requires_vat_number(db, client):
  super_admin = create_super_admin()
  payload = _create_payload()
  payload.pop('vat_number')

  body = client.post('/company', json=payload, headers=auth_header(super_admin)).get_json()

  assert body['status'] == 'ko'
  assert 'Partita IVA' in body['message']


def test_create_company_persists_legal_fields_with_optional_tax_code_empty(db, client):
  super_admin = create_super_admin()

  body = client.post('/company', json=_create_payload(), headers=auth_header(super_admin)).get_json()

  assert body['status'] == 'ok'
  company = get_by_id(Company, body['company']['id'])
  assert company.legal_name == 'Attività SRL'
  assert company.address == 'Via Test 1'
  assert company.city == 'Bari (BA)'
  assert company.tax_code is None


def test_create_company_persists_optional_tax_code(db, client):
  super_admin = create_super_admin()

  body = client.post(
    '/company', json=_create_payload(tax_code='02735550747'), headers=auth_header(super_admin)
  ).get_json()

  assert body['status'] == 'ok'
  company = get_by_id(Company, body['company']['id'])
  assert company.tax_code == '02735550747'


def test_create_company_stores_logo(db, client, monkeypatch):
  _fake_upload(monkeypatch)
  super_admin = create_super_admin()

  response = client.post(
    '/company',
    data={
      'data': json.dumps(_create_payload()),
      'logo': (BytesIO(FAKE_PNG), 'logo.png', 'image/png'),
    },
    headers=auth_header(super_admin),
  )

  body = response.get_json()
  assert body['status'] == 'ok'
  company = get_by_id(Company, body['company']['id'])
  assert company.logo.endswith(f'{company.id}.png')
  assert '/company/logo/' in company.logo


def test_serve_company_logo_returns_the_file(db, client):
  super_admin = create_super_admin()
  folder = get_full_path(STATIC_FOLDER, LOGO_SUBFOLDER)
  os.makedirs(folder, exist_ok=True)
  with open(os.path.join(folder, 'served.png'), 'wb') as logo_file:
    logo_file.write(FAKE_PNG)

  response = client.get('/company/logo/served.png', headers=auth_header(super_admin))

  assert response.status_code == 200
  assert response.data == FAKE_PNG


def test_update_company_updates_legal_fields(db, client):
  super_admin = create_super_admin()
  company = create_company()

  body = client.put(
    f'/company/{company.id}',
    json={'name': company.name, 'legal_name': 'Rinominata SRL', 'address': 'Via Nuova 9', 'city': 'Lecce (LE)'},
    headers=auth_header(super_admin),
  ).get_json()

  assert body['status'] == 'ok'
  refreshed = get_by_id(Company, company.id)
  assert refreshed.legal_name == 'Rinominata SRL'
  assert refreshed.city == 'Lecce (LE)'


def test_update_company_name_only_keeps_legal_fields(db, client):
  super_admin = create_super_admin()

  body = client.put(f'/company/{db.id}', json={'name': 'Solo nome nuovo'}, headers=auth_header(super_admin)).get_json()

  assert body['status'] == 'ok'
  refreshed = get_by_id(Company, db.id)
  assert refreshed.name == 'Solo nome nuovo'
  assert refreshed.legal_name == 'Test Company SRL'


def test_update_company_rejects_clearing_a_required_legal_field(db, client):
  super_admin = create_super_admin()

  body = client.put(
    f'/company/{db.id}', json={'name': db.name, 'legal_name': ''}, headers=auth_header(super_admin)
  ).get_json()

  assert body['status'] == 'ko'
  assert 'Ragione sociale' in body['message']


def test_create_company_persists_activity_hours(db, client):
  super_admin = create_super_admin()

  body = client.post(
    '/company',
    json=_create_payload(activity_start_time='08:00', activity_end_time='18:30'),
    headers=auth_header(super_admin),
  ).get_json()

  assert body['status'] == 'ok'
  company = get_by_id(Company, body['company']['id'])
  assert company.activity_start_time == time(8, 0)
  assert company.activity_end_time == time(18, 30)


def test_create_company_leaves_activity_hours_empty_when_not_sent(db, client):
  super_admin = create_super_admin()

  body = client.post('/company', json=_create_payload(), headers=auth_header(super_admin)).get_json()

  assert body['status'] == 'ok'
  company = get_by_id(Company, body['company']['id'])
  assert company.activity_start_time is None
  assert company.activity_end_time is None


def test_create_company_rejects_half_an_activity_window(db, client):
  super_admin = create_super_admin()

  body = client.post(
    '/company', json=_create_payload(activity_start_time='08:00'), headers=auth_header(super_admin)
  ).get_json()

  assert body['status'] == 'ko'
  assert 'inizio' in body['message']


def test_create_company_rejects_an_end_before_the_start(db, client):
  super_admin = create_super_admin()

  body = client.post(
    '/company',
    json=_create_payload(activity_start_time='18:00', activity_end_time='08:00'),
    headers=auth_header(super_admin),
  ).get_json()

  assert body['status'] == 'ko'
  assert 'successivo' in body['message']


def test_create_company_rejects_a_malformed_activity_hour(db, client):
  super_admin = create_super_admin()

  body = client.post(
    '/company',
    json=_create_payload(activity_start_time='mattina', activity_end_time='18:00'),
    headers=auth_header(super_admin),
  ).get_json()

  assert body['status'] == 'ko'
  assert 'HH:MM' in body['message']


def test_update_company_updates_activity_hours(db, client):
  super_admin = create_super_admin()

  body = client.put(
    f'/company/{db.id}',
    json={'name': db.name, 'activity_start_time': '07:30', 'activity_end_time': '17:00'},
    headers=auth_header(super_admin),
  ).get_json()

  assert body['status'] == 'ok'
  refreshed = get_by_id(Company, db.id)
  assert refreshed.activity_start_time == time(7, 30)
  assert refreshed.activity_end_time == time(17, 0)


def test_update_company_checks_the_hour_it_does_not_receive_against_the_saved_one(db, client):
  """In modifica si valida solo ciò che arriva: l'altro estremo è quello a DB."""
  super_admin = create_super_admin()
  client.put(
    f'/company/{db.id}',
    json={'name': db.name, 'activity_start_time': '08:00', 'activity_end_time': '18:00'},
    headers=auth_header(super_admin),
  )

  body = client.put(
    f'/company/{db.id}',
    json={'name': db.name, 'activity_end_time': '07:00'},
    headers=auth_header(super_admin),
  ).get_json()

  assert body['status'] == 'ko'
  assert 'successivo' in body['message']


def test_create_company_persists_anomaly_emails(db, client):
  super_admin = create_super_admin()
  payload = _create_payload(anomaly_emails=[' a@example.com ', 'b@example.com', ''])

  body = client.post('/company', json=payload, headers=auth_header(super_admin)).get_json()

  assert body['status'] == 'ok'
  assert body['company']['anomaly_emails'] == ['a@example.com', 'b@example.com']


def test_update_company_rejects_invalid_anomaly_emails(db, client):
  super_admin = create_super_admin()
  company = create_company()

  for invalid in (['non-una-email'], 'a@example.com', ['a@example.com'] * 11):
    body = client.put(
      f'/company/{company.id}', json={'name': 'Nome', 'anomaly_emails': invalid}, headers=auth_header(super_admin)
    ).get_json()
    assert body['status'] == 'ko'


def test_update_company_without_anomaly_emails_keeps_the_existing_ones(db, client):
  super_admin = create_super_admin()
  company = create_company()
  client.put(
    f'/company/{company.id}',
    json={'name': 'Nome', 'anomaly_emails': ['a@example.com']},
    headers=auth_header(super_admin),
  )

  body = client.put(f'/company/{company.id}', json={'name': 'Altro'}, headers=auth_header(super_admin)).get_json()

  assert body['company']['anomaly_emails'] == ['a@example.com']
