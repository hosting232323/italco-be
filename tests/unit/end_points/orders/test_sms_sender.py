from datetime import date, datetime, time, timedelta, timezone
import hashlib
from urllib.parse import urlsplit

import src.end_points.orders.sms_sender as sms_sender
from database_api import Session
from src import allowed_origins
from src.database.schema import OrderTrackingToken
from src.end_points.orders.sms_sender import delay_sms_check, get_order_link

from tests.unit.factories import (
  create_order,
  create_product,
  create_schedule,
  customer_with_service,
  link_order_to_schedule,
)


def test_get_order_link_uses_secure_token_and_allowlisted_origin(app, db):
  order = create_order()

  with app.test_request_context(headers={'Origin': allowed_origins[0]}):
    link = get_order_link(order)

  parsed_link = urlsplit(link)
  token = parsed_link.fragment
  assert f'{parsed_link.scheme}://{parsed_link.netloc}' == allowed_origins[0]
  assert parsed_link.path == '/order/track'
  assert len(token) >= 40

  with Session() as session:
    tracking_token = session.query(OrderTrackingToken).filter_by(order_id=order.id).one()

  assert tracking_token.token_hash == hashlib.sha256(token.encode('utf-8')).hexdigest()
  assert tracking_token.token_hash != token


def test_get_order_link_ignores_untrusted_origin(app, db):
  order = create_order()

  with app.test_request_context(headers={'Origin': 'https://attacker.example'}):
    link = get_order_link(order)

  assert urlsplit(link).scheme + '://' + urlsplit(link).netloc == allowed_origins[0]


def test_delay_sms_check_disabled_in_dev(db, monkeypatch):
  monkeypatch.setattr(sms_sender, 'IS_DEV', True)
  calls = []
  monkeypatch.setattr(sms_sender, 'send_sms', lambda *args: calls.append(args))
  order = create_order(addressee_contact='+390000000')

  delay_sms_check(order, None)

  assert calls == []


def test_delay_sms_check_skipped_without_contact(db, monkeypatch):
  monkeypatch.setattr(sms_sender, 'IS_DEV', False)
  calls = []
  monkeypatch.setattr(sms_sender, 'send_sms', lambda *args: calls.append(args))

  delay_sms_check(create_order(), None)

  assert calls == []


def test_delay_sms_check_sends_message_with_slot(app, db, monkeypatch):
  monkeypatch.setattr(sms_sender, 'IS_DEV', False)
  monkeypatch.setenv('VONAGE_API_KEY', 'key')
  monkeypatch.setenv('VONAGE_API_SECRET', 'secret')
  sent = []
  monkeypatch.setattr(sms_sender, 'send_sms', lambda *args: sent.append(args))

  customer, _, service_user, _ = customer_with_service()
  order = create_order(addressee_contact='+391112223', booking_date=date(2026, 7, 20))
  create_product(order, service_user)
  item = link_order_to_schedule(order, create_schedule(), start_time_slot=time(9, 0), end_time_slot=time(11, 0))

  with app.test_request_context(headers={'Origin': 'https://fe.example.com'}):
    delay_sms_check(order, item)

  assert len(sent) == 1
  key, secret, sender, contact, message = sent[0]
  assert (key, secret, sender, contact) == ('key', 'secret', 'HUBSTRA ITALCO.MI', '+391112223')
  assert message.startswith('HUBSTRA ITALCO.MI - Gentile Cliente')
  assert 'riprogrammata' in message
  assert '09:00' in message and '11:00' in message
  assert customer.nickname in message


def _token_expiry(order):
  with Session() as session:
    return session.query(OrderTrackingToken).filter_by(order_id=order.id).one().expires_at


def test_tracking_token_lasts_seven_days_after_the_booking_date(db):
  booking = date.today() + timedelta(days=20)
  order = create_order(booking_date=booking)

  sms_sender.create_order_tracking_token(order)

  assert _token_expiry(order).date() == booking + timedelta(days=7)


def test_tracking_token_without_booking_date_or_in_the_past_lasts_seven_days_from_today(db):
  today = datetime.now(timezone.utc).date()
  no_date = create_order()
  past = create_order(booking_date=today - timedelta(days=30))

  sms_sender.create_order_tracking_token(no_date)
  sms_sender.create_order_tracking_token(past)

  assert _token_expiry(no_date).date() == today + timedelta(days=7)
  assert _token_expiry(past).date() == today + timedelta(days=7)
