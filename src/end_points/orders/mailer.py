import os
from html import escape

from sqlalchemy import and_

from api.settings import IS_DEV
from api.email import send_email
from api.storage import get_full_path
from database_api import Session
from .queries import get_order_photos
from ... import STATIC_FOLDER
from ...database.enum import OrderStatus
from ...database.schema import Company, Order, User, CustomerUserInfo, ServiceUser, Product


DEV_MAILS = ['coppolagabriele973@gmail.com', 'colasanto.giovanni.inf@gmail.com']


def get_company(order: Order) -> Company | None:
  with Session() as session:
    return session.get(Company, order.company_id)


def get_mails(order: Order):
  if IS_DEV:
    return DEV_MAILS
  company = get_company(order)
  company_mails = (company.anomaly_emails or []) if company else []
  user_info = get_user_mail(order)
  customer_mails = [user_info.email, user_info.notification_email] if user_info else []
  return list(set(company_mails + [mail for mail in customer_mails if mail]))


def build_signature(company: Company | None) -> dict:
  # Dati legali dell'attività che consegna, gli stessi stampati nei PDF.
  name = (company.legal_name or company.name) if company else None
  lines = [name]
  if company and (company.address or company.city):
    lines.append(f'Sede legale: {", ".join(part for part in (company.address, company.city) if part)}')
  if company and company.vat_number:
    lines.append(f'P. IVA {company.vat_number}')
  lines = [line for line in lines if line]
  return {
    'text': '\n'.join(['--', 'Hubstra', *lines]),
    'html': (
      '<hr style="border:none;border-top:1px solid #ddd;margin:12px 0">'
      '<div style="font-size:12px;color:#666;line-height:1.5">'
      + '<br>'.join(['<strong>Hubstra</strong>', *(escape(line) for line in lines)])
      + '</div>'
    ),
  }


def mailer_check(order: Order, data: dict, motivation: str | None):
  if IS_DEV:
    return

  if (
    ('status' in data and data['status'] in [OrderStatus.NOT_DELIVERED, OrderStatus.TO_RESCHEDULE])
    or ('anomaly' in data and data['anomaly'] is True)
    or ('delay' in data and data['delay'] is True)
  ):
    icons = []
    states = []
    if order.status == OrderStatus.TO_RESCHEDULE:
      icons.append('🚧')
      states.append('da rischedulare')
    elif order.status == OrderStatus.NOT_DELIVERED:
      icons.append('❌')
      states.append('non completato')
    if data.get('delay', False):
      icons.append('⏳')
      states.append('in ritardo')
    if data.get('anomaly', False):
      icons.append('⚠')
      states.append('con anomalia')

    motivation_text = motivation or 'Nessuna motivazione fornita'
    subject = f'{" ".join(icons)} Ordine {order.id} {order.addressee} {" ".join(states)}'
    text = (
      f'{" ".join(icons)} Ordine {order.id} {" ".join(states)}.\n'
      f'Motivazione: {motivation_text}\nNote Punto Vendita: {order.customer_note}'
    )
    attachments = build_photo_attachments(order.id)
    photo_line = f'<br>Foto: {len(attachments)} in allegato' if attachments else '<br>Nessuna foto disponibile'
    html = (
      f'{" ".join(icons)} Ordine {order.id} {" ".join(states)}.<br>Motivazione: {motivation_text}'
      f'<br>Note Punto Vendita: {order.customer_note}{photo_line}'
    )

    signature = build_signature(get_company(order))
    for mail in get_mails(order):
      send_email(
        mail,
        {'text': text, 'html': html},
        subject,
        attachments=attachments,
        signature=signature,
      )


def build_photo_attachments(order_id: int) -> list[dict]:
  attachments = []
  folder = get_full_path(STATIC_FOLDER, 'photos')
  for photo in get_order_photos(order_id):
    filename = os.path.basename(photo.link)
    with open(os.path.join(folder, filename), 'rb') as file:
      attachments.append({'content': file.read(), 'filename': filename})
  return attachments


def get_user_mail(order: Order) -> CustomerUserInfo:
  with Session() as session:
    return (
      session.query(CustomerUserInfo)
      .join(User, User.id == CustomerUserInfo.user_id)
      .join(ServiceUser, ServiceUser.user_id == User.id)
      .join(Product, and_(Product.service_user_id == ServiceUser.id, Product.order_id == order.id))
      .first()
    )
