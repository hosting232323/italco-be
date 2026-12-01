from datetime import datetime, timezone
from sqlalchemy import and_, desc, or_, cast, Date
from sqlalchemy.orm import Session as session_type

from database_api import Session
from database_api.operations import db_session_decorator
from ...utils.date import handle_date
from ...utils.query import limit_per_entity
from ...database.enum import OrderType, UserRole, ScheduleType
from ..rae.queries import get_product_and_group
from ...database.schema import (
  Order,
  History,
  Product,
  ServiceUser,
  Service,
  User,
  CustomerUserInfo,
  CollectionPoint,
  Photo,
  Schedule,
  DeliveryUserInfo,
  CustomerGroup,
  ScheduleItem,
  ScheduleItemOrder,
  Transport,
  OrderTrackingToken,
)


def query_orders(
  filters: list, limit: int = None, customer_id: int = None
) -> list[tuple[Order, Product, ServiceUser, Service, User, CollectionPoint, Transport, CustomerUserInfo]]:
  with Session() as session:
    query = (
      session.query(Order, Product, ServiceUser, Service, User, CollectionPoint, Transport, CustomerUserInfo)
      .join(Product, Product.order_id == Order.id)
      .outerjoin(CollectionPoint, Product.collection_point_id == CollectionPoint.id)
      .outerjoin(Transport, Product.transport_id == Transport.id)
      .join(ServiceUser, Product.service_user_id == ServiceUser.id)
      .join(Service, ServiceUser.service_id == Service.id)
      .join(User, ServiceUser.user_id == User.id)
      .outerjoin(CustomerUserInfo, CustomerUserInfo.user_id == User.id)
    )

    if customer_id:
      query = query.filter(User.id == customer_id)

    for filter in filters:
      value = filter['value']
      if filter['field'] == 'work_date':
        if type(value) is list:
          query = query.filter(
            or_(
              and_(Order.booking_date >= handle_date(value[0]), Order.booking_date <= handle_date(value[1])),
              and_(Order.dpc >= handle_date(value[0]), Order.dpc <= handle_date(value[1])),
            )
          )
        else:
          query = query.filter(or_(Order.booking_date == handle_date(value), Order.dpc == handle_date(value)))
        continue

      model = globals()[filter['model']] if filter['model'] not in ['CustomerUser', 'DeliveryUser'] else User
      field = getattr(model, filter['field'])
      if filter['model'] == 'DeliveryUser' and field == User.id:
        query = (
          query.join(ScheduleItemOrder, ScheduleItemOrder.order_id == Order.id)
          .join(ScheduleItem, ScheduleItem.id == ScheduleItemOrder.schedule_item_id)
          .join(Schedule, Schedule.id == ScheduleItem.schedule_id)
          .join(
            DeliveryUserInfo,
            and_(DeliveryUserInfo.transport_id == Schedule.transport_id, DeliveryUserInfo.user_id == value),
          )
        )
        continue

      if model == Schedule:
        query = (
          query.join(ScheduleItemOrder, ScheduleItemOrder.order_id == Order.id)
          .join(ScheduleItem, ScheduleItem.id == ScheduleItemOrder.schedule_item_id)
          .join(Schedule, Schedule.id == ScheduleItem.schedule_id)
        )
      elif model == CustomerGroup:
        query = query.join(CustomerGroup, CustomerGroup.id == User.customer_group_id)

      if (
        field
        in [
          Order.created_at,
          Order.dpc,
          Order.booking_date,
          Order.drc,
          Order.updated_at,
          Order.confirmation_date,
          Order.completion_date,
        ]
        and type(value) is list
      ):
        query = query.filter(field >= handle_date(value[0]), field <= handle_date(value[1]))
      elif field in [Order.created_at, Order.updated_at]:
        query = query.filter(cast(field, Date) == value)
      elif field == Order.addressee:
        query = query.filter(field.ilike(f'%{value}%'))
      elif type(value) is list:
        query = query.filter(Order.id.in_(value))
      else:
        query = query.filter(field == value)

    return limit_per_entity(query.order_by(desc(Order.created_at)), Order.id, limit).all()


@db_session_decorator(commit=False)
def query_products(order: Order, session: session_type = None) -> list[Product]:
  return session.query(Product).filter(Product.order_id == order.id).all()


@db_session_decorator(commit=False)
def query_service_users(
  service_ids: list[int], user_id: int, type: OrderType, session: session_type = None
) -> list[ServiceUser]:
  return (
    session.query(ServiceUser)
    .join(Service, Service.id == ServiceUser.service_id)
    .filter(ServiceUser.user_id == user_id, ServiceUser.service_id.in_(service_ids), Service.type == type)
    .all()
  )


def format_query_result(
  tupla: tuple[Order, Product, ServiceUser, Service, User, CollectionPoint, Transport, CustomerUserInfo],
  list: list[dict],
) -> list[dict]:
  for element in list:
    if element['id'] == tupla[0].id:
      add_service(element, tupla[3], tupla[1], tupla[5], tupla[6], tupla[2].price)
      return list

  customer_user_info: CustomerUserInfo = tupla[7]
  output = {
    **tupla[0].to_dict(),
    'price': 0,
    'products': {},
    'user': {
      **tupla[4].format_user(),
      'company_name': customer_user_info.company_name if customer_user_info else None,
      'name': customer_user_info.name if customer_user_info else None,
    },
  }
  add_service(output, tupla[3], tupla[1], tupla[5], tupla[6], tupla[2].price)
  list.append(output)
  return list


def annotate_schedule_times(orders: list[dict]) -> None:
  """Aggiunge `schedule_start_time` / `schedule_end_time` (HH:MM) agli ordini nel borderò.

  Gli orari sono quelli della tappa dell'ordine; con più borderò vale l'ultimo. Una sola
  query per l'intera lista.
  """
  if not orders:
    return

  with Session() as session:
    rows = (
      session.query(ScheduleItemOrder.order_id, ScheduleItem.start_time_slot, ScheduleItem.end_time_slot)
      .join(ScheduleItem, ScheduleItem.id == ScheduleItemOrder.schedule_item_id)
      .join(Schedule, Schedule.id == ScheduleItem.schedule_id)
      .filter(ScheduleItemOrder.order_id.in_([order['id'] for order in orders]))
      .filter(ScheduleItem.operation_type == ScheduleType.ORDER)
      .order_by(desc(Schedule.date), desc(Schedule.id), desc(ScheduleItem.id))
      .all()
    )

  times = {}
  for order_id, start, end in rows:
    times.setdefault(order_id, (start, end))
  for order in orders:
    start, end = times.get(order['id'], (None, None))
    order['schedule_start_time'] = start.strftime('%H:%M') if start else None
    order['schedule_end_time'] = end.strftime('%H:%M') if end else None


def add_service(
  object: dict,
  service: Service,
  product: Product,
  collection_point: CollectionPoint,
  transport: Transport,
  price: float,
) -> dict:
  if product.name not in object['products'].keys():
    object['products'][product.name] = {'services': [], 'collected': product.collected}
    if product.release_transport_id:
      object['products'][product.name]['release_transport_id'] = product.release_transport_id
    if product.release_collection_point_id:
      object['products'][product.name]['release_collection_point_id'] = product.release_collection_point_id
    if collection_point:
      object['products'][product.name]['collection_point'] = collection_point.to_dict()
    elif transport:
      object['products'][product.name]['transport'] = transport.to_dict()

  if next(
    (service for service in object['products'][product.name]['services'] if service['product_id'] == product.id),
    None,
  ):
    return

  object['price'] += price
  object['products'][product.name]['services'].append(service.to_dict())
  object['products'][product.name]['services'][-1]['product_id'] = product.id
  if product.rae_product_id:
    object['products'][product.name]['rae_product'] = get_product_and_group(product.rae_product_id)


def get_order_photos(order_id: int) -> list[Photo]:
  with Session() as session:
    return session.query(Photo).filter(Photo.order_id == order_id, Photo.archived_at.is_(None)).all()


def get_selling_point(order: Order) -> User:
  with Session() as session:
    return (
      session.query(User)
      .join(ServiceUser, User.id == ServiceUser.user_id)
      .join(Product, and_(ServiceUser.id == Product.service_user_id, Product.order_id == order.id))
      .first()
    )


def get_order_by_external_id_and_customer(external_id: str, customer_id: str) -> Order:
  with Session() as session:
    return (
      session.query(Order)
      .join(Product, and_(Order.id == Product.order_id, Order.external_id == external_id))
      .join(ServiceUser, and_(Product.service_user_id == ServiceUser.id, ServiceUser.user_id == customer_id))
      .first()
    )


def get_order_by_external_id(external_id: str) -> Order:
  with Session() as session:
    return session.query(Order).filter(Order.external_id == external_id).first()


def user_can_access_order(user: User, order_id: int, session) -> bool:
  """Role-specific ownership check; the request's company scope stays active."""
  if user.role in (UserRole.ADMIN, UserRole.OPERATOR, UserRole.SUPER_ADMIN):
    return True

  if user.role == UserRole.CUSTOMER:
    owned_count = (
      session.query(Product.id)
      .join(ServiceUser, ServiceUser.id == Product.service_user_id)
      .filter(Product.order_id == order_id, ServiceUser.user_id == user.id)
      .count()
    )
    total_count = session.query(Product.id).filter(Product.order_id == order_id).count()
    return total_count > 0 and owned_count == total_count

  if user.role == UserRole.DELIVERY:
    return (
      session.query(Schedule.id)
      .join(DeliveryUserInfo, DeliveryUserInfo.transport_id == Schedule.transport_id)
      .join(ScheduleItem, ScheduleItem.schedule_id == Schedule.id)
      .join(
        ScheduleItemOrder,
        and_(
          ScheduleItemOrder.schedule_item_id == ScheduleItem.id,
          ScheduleItemOrder.order_id == order_id,
        ),
      )
      .filter(
        DeliveryUserInfo.user_id == user.id,
        ScheduleItem.operation_type == ScheduleType.ORDER,
      )
      .first()
      is not None
    )

  return False


def get_order_by_tracking_token(token_hash: str) -> Order | None:
  with Session() as session:
    tracking = (
      session.query(OrderTrackingToken)
      .filter(
        OrderTrackingToken.token_hash == token_hash,
        OrderTrackingToken.expires_at > datetime.now(timezone.utc),
      )
      .first()
    )
    return session.query(Order).filter(Order.id == tracking.order_id).first() if tracking else None


def get_all_histories_by_order_id(order_id: int) -> list[History]:
  with Session() as session:
    return session.query(History).filter(History.order_id == order_id).order_by(History.created_at).all()
