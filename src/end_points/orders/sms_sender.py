import os
import hashlib
import secrets
from datetime import datetime, time, timedelta, timezone
from flask import request
from api.sms import send_sms
from database_api import Session

from api.settings import IS_DEV
from ... import allowed_origins
from .queries import get_selling_point
from ...database.schema import Order, OrderTrackingToken, ScheduleItem


# Mittente e apertura del testo di ogni SMS: sempre questo nome, per tutte le attività.
SMS_SENDER = 'HUBSTRA ITALCO.MI'

# Giorni di validità del link di tracciamento dopo la data di consegna prevista.
TRACKING_TOKEN_DAYS_AFTER_BOOKING = 7


def format_time_slot(value) -> str:
  # Le fasce orarie possono essere time (dal DB) o stringhe 'HH:MM' (dal payload
  # appena assegnato all'entità e non ancora ricaricato).
  return value.strftime('%H:%M') if hasattr(value, 'strftime') else str(value)[:5]


def delay_sms_check(order: Order, schedule_item: ScheduleItem):
  if not IS_DEV and order.addressee_contact:
    send_sms(
      os.environ['VONAGE_API_KEY'],
      os.environ['VONAGE_API_SECRET'],
      SMS_SENDER,
      order.addressee_contact,
      f'{SMS_SENDER} - Gentile Cliente, la consegna relativa al Punto Vendita: '
      f'{get_selling_point(order).nickname}, '
      f'è stata riprogrammata per il {order.booking_date}, fascia {format_time_slot(schedule_item.start_time_slot)}'
      f" - {format_time_slot(schedule_item.end_time_slot)}. Riceverà un preavviso di 30 minuti prima dell'arrivo. "
      f'Per monitorare ogni fase della sua consegna clicchi il link in questione {get_order_link(order)}. La preghiamo'
      'di garantire la presenza e la reperibilità al numero indicato. Buona Giornata!',
    )


def create_order_tracking_token(order: Order) -> str:
  token = secrets.token_urlsafe(32)
  token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
  today = datetime.now(timezone.utc).date()
  # Vale fino a fine giornata, N giorni dopo la consegna prevista (mai prima di oggi + N).
  last_day = max(order.booking_date or today, today) + timedelta(days=TRACKING_TOKEN_DAYS_AFTER_BOOKING)
  with Session() as session:
    session.add(
      OrderTrackingToken(
        company_id=order.company_id,
        order_id=order.id,
        token_hash=token_hash,
        expires_at=datetime.combine(last_day, time.max, tzinfo=timezone.utc),
      )
    )
    session.commit()

  return token


def get_order_link(order: Order) -> str:
  token = create_order_tracking_token(order)
  request_origin = request.headers.get('Origin')
  base_url = request_origin if request_origin in allowed_origins else allowed_origins[0]
  return f'{base_url}/order/track#{token}'
