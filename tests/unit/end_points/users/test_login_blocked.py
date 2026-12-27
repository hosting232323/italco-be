"""Interruttore che sospende l'accesso: acceso, nessuno entra, nemmeno chi era già collegato."""

import ast
from pathlib import Path

import pytest

from api.users.security import hash_password

import src.end_points.users as users_endpoints
from src.database.enum import UserRole

from tests.unit.factories import create_super_admin, create_user


def test_login_is_blocked_by_default_in_the_code():
  # La conftest lo spegne per gli altri test: qui si legge il valore scritto nel sorgente.
  tree = ast.parse(Path(users_endpoints.__file__).read_text(encoding='utf-8'))
  values = [
    node.value.value
    for node in tree.body
    if isinstance(node, ast.Assign) and any(getattr(t, 'id', None) == 'LOGIN_BLOCKED' for t in node.targets)
  ]
  assert values == [True]


@pytest.fixture
def blocked(monkeypatch):
  monkeypatch.setattr(users_endpoints, 'LOGIN_BLOCKED', True)


@pytest.mark.parametrize('role', [UserRole.ADMIN, UserRole.OPERATOR, UserRole.DELIVERY, UserRole.CUSTOMER])
def test_login_refused_for_every_role(client, blocked, role):
  create_user(role, nickname=f'bloccato-{role.value}', password=hash_password('pw-giusta'))

  response = client.post('/user/login', json={'email': f'bloccato-{role.value}', 'password': 'pw-giusta'})

  assert response.get_json() == {'status': 'ko', 'message': users_endpoints.LOGIN_BLOCKED_MESSAGE}
  assert 'refresh_token' not in response.headers.get('Set-Cookie', '')


def test_login_refused_for_super_admin(client, blocked):
  super_admin = create_super_admin()
  super_admin_nickname = super_admin.nickname

  response = client.post('/user/login', json={'email': super_admin_nickname, 'password': 'qualsiasi'})

  assert response.get_json()['status'] == 'ko'
  assert 'access_token' not in response.get_json()


def test_login_refused_from_the_delivery_app(client, blocked):
  create_user(UserRole.DELIVERY, nickname='autista-app', password=hash_password('pw-app'))

  response = client.post(
    '/user/login',
    json={'email': 'autista-app', 'password': 'pw-app'},
    headers={'X-Delivery-Platform': 'android', 'X-Delivery-Build': '999999'},
  )

  assert response.get_json() == {'status': 'ko', 'message': users_endpoints.LOGIN_BLOCKED_MESSAGE}


def test_open_session_cannot_be_refreshed(client, monkeypatch):
  create_user(UserRole.DELIVERY, nickname='gia-dentro', password=hash_password('pw'))
  assert client.post('/user/login', json={'email': 'gia-dentro', 'password': 'pw'}).get_json()['status'] == 'ok'

  monkeypatch.setattr(users_endpoints, 'LOGIN_BLOCKED', True)
  refresh = client.post('/user/refresh')

  assert refresh.status_code == 401
  assert refresh.get_json()['status'] == 'session'
