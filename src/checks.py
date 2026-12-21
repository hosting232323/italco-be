"""Check di produzione: report su Telegram dei dati corrotti e dei file che
non tornano fra database e STATIC_FOLDER.

Li lancia il container italco-be-jobs (gitlab/deploy.yml, solo in produzione)
con `python -m src.checks` agli orari di CHECKS_TIMES (jobs.sh): l'endpoint
/checks chiamato da cron-job.org non c'e' piu'.
"""

import logging
import os
import re
import threading
import time
import traceback
from datetime import datetime, timezone
from sqlalchemy import or_, cast, String

from database_api import Session, set_database
from api.storage import check_mismatch
from api.telegram import send_telegram_error, send_telegram_message
from sqlalchemy.orm import Session as session_type
from . import DATABASE_URL, STATIC_FOLDER
from .backup import wait_for_threads
from .database.schema import (
  Order,
  Product,
  ServiceUser,
  Service,
  Schedule,
  Photo,
  History,
  DtrDocument,
  FirFirstDocument,
  FirFourthDocument,
  OrderTrackingToken,
)


missing_photos_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'assets', 'missing_photos.txt')
with open(missing_photos_path, 'r', encoding='utf-8') as file:
  MISSING_PHOTOS = [int(id) for id in re.findall(r'id:\s*(\d+)', file.read())]

logger = logging.getLogger(__name__)


def run_checks():
  # I report partono su Telegram in thread daemon (send_telegram_message e
  # check_mismatch di generic-lib): si aspettano, altrimenti l'uscita del
  # processo li interromperebbe prima dell'invio. Senza piu' l'endpoint nessun
  # hook di Flask segnala un errore: lo si manda qui, poi il processo esce con
  # errore e jobs.sh lo scrive nel log del container.
  started_at = time.monotonic()
  before = set(threading.enumerate())
  try:
    trigger_checks(STATIC_FOLDER)
  except Exception:
    send_telegram_error(traceback.format_exc(), endpoint=False)
    raise
  finally:
    wait_for_threads(before)
  logger.info('checks: terminati in %ds', round(time.monotonic() - started_at))


def delete_expired_tracking_tokens() -> int:
  # I link di tracciamento scadono dopo la consegna prevista: una volta scaduti non
  # servono più a nessuno e non si tengono.
  with Session() as session:
    deleted = (
      session.query(OrderTrackingToken)
      .filter(OrderTrackingToken.expires_at < datetime.now(timezone.utc))
      .delete(synchronize_session=False)
    )
    session.commit()
  return deleted


def trigger_checks(folder):
  delete_expired_tracking_tokens()
  database_integrity_test()
  check_mismatch(get_all_photos(), folder, 'Photos', 'photos')
  check_mismatch(get_all_documents(DtrDocument), folder, 'DTR Documents', 'dtr-documents')
  check_mismatch(get_all_documents(FirFirstDocument), folder, 'First Copy FIR Documents', 'fir-first-document')
  check_mismatch(get_all_documents(FirFourthDocument), folder, 'Fourth FIR Copy Documents', 'fir-fourth-document')

  return {'status': 'ok', 'message': 'Check eseguiti con successo'}


def database_integrity_test():
  with Session() as session:
    checks = get_checks()
    message_lines = ['*📊 Report Dati Corrotti*']

    for check in checks:
      message_lines.append(f'\n*{check["name"]}:*')

      results = check['query_fn'](session)

      if results:
        for item in results:
          message_lines.append(check['formatter'](item))
      else:
        message_lines.append(check['empty_msg'])

  send_telegram_message('\n'.join(message_lines))


def get_all_photos() -> list[str]:
  with Session() as session:
    return [row.link.rsplit('/', 1)[-1] for row in session.query(Photo).filter(Photo.id.not_in(MISSING_PHOTOS)).all()]


def get_all_documents(model) -> list[str]:
  with Session() as session:
    return [row.link.rsplit('/', 1)[-1] for row in session.query(model).all()]


def get_checks():
  return [
    {
      'name': 'Ordini con servizi di tipo incompatibile',
      'query_fn': check_order_service_types,
      'formatter': format_order_service_types,
      'empty_msg': 'Tutti i servizi coincidono con il tipo del proprio ordine.',
    },
    {
      'name': '⚠️ Schedules con problemi',
      'query_fn': check_schedules,
      'formatter': format_schedule_issue,
      'empty_msg': '✔️ Nessun problema trovato.',
    },
    {
      'name': '❌ Ordini senza utente',
      'query_fn': check_orders_no_user,
      'formatter': format_order,
      'empty_msg': '✔️ Nessun ordine senza utente.',
    },
    {
      'name': '❌ Ordini senza prodotti',
      'query_fn': check_orders_no_product,
      'formatter': format_order,
      'empty_msg': '✔️ Nessun ordine senza prodotti.',
    },
    {
      'name': '❌ Storico non valido',
      'query_fn': check_history_invalid_status,
      'formatter': format_history_invalid,
      'empty_msg': '✔️ Nessun ordine con storico non valido.',
    },
  ]


def check_schedules(session: session_type):
  results = []
  for sched in session.query(Schedule).all():
    missing = []
    if not sched.schedule_item:
      missing.append('ScheduleItem')
    if missing:
      results.append(
        {
          'schedule_id': sched.id,
          'date': sched.date.isoformat(),
          'transport_id': sched.transport_id,
          'missing': missing,
        }
      )
  return results


def check_orders_no_user(session: session_type):
  orders = session.query(Order).outerjoin(Product).outerjoin(ServiceUser).filter(ServiceUser.id.is_(None)).all()
  return [{'order_id': o.id, 'status': o.status.value} for o in orders]


def check_orders_no_product(session: session_type):
  orders = session.query(Order).outerjoin(Product).filter(Product.id.is_(None)).all()
  return [{'order_id': o.id, 'status': o.status.value} for o in orders]


def check_history_invalid_status(session: session_type):
  return (
    session.query(History)
    .filter(
      or_(
        History.status.is_(None),
        cast(History.status['value'], String) == 'null',
        cast(History.status['type'], String) == 'null',
      )
    )
    .all()
  )


def format_schedule_issue(s):
  missing_str = ', '.join(s['missing'])
  return (
    f'- Schedule ID {s["schedule_id"]} | Data: {s["date"]} | Trasporto: {s["transport_id"]} | Mancano: {missing_str}'
  )


def format_order(o):
  return f'- Order ID {o["order_id"]} | Stato: {o["status"]}'


def format_history_invalid(h):
  return f'- History ID {h.id} | Order ID: {h.order_id} | Status: {h.status}'


def check_order_service_types(session):
  rows = (
    session.query(Order, Product, ServiceUser, Service)
    .join(Product, Product.order_id == Order.id)
    .join(ServiceUser, ServiceUser.id == Product.service_user_id)
    .join(Service, Service.id == ServiceUser.service_id)
    .filter(Order.type != Service.type)
    .order_by(Order.company_id, Order.id, Product.id)
    .all()
  )
  return [
    {
      'company_id': order.company_id,
      'order_id': order.id,
      'status': order.status.name,
      'order_type': order.type.name,
      'product_id': product.id,
      'service_user_id': service_user.id,
      'service_id': service.id,
      'service_type': service.type.name,
    }
    for order, product, service_user, service in rows
  ]


def format_order_service_types(row):
  return (
    f'- Company {row["company_id"]} | Order {row["order_id"]} ({row["status"]}, {row["order_type"]})'
    f' | Product {row["product_id"]} | ServiceUser {row["service_user_id"]}'
    f' | Service {row["service_id"]}: {row["service_type"]}'
  )


if __name__ == '__main__':
  # Come src/__main__.py per l'API: l'import di src non apre il database.
  logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
  set_database(DATABASE_URL)
  run_checks()
