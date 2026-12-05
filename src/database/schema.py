from sqlalchemy.orm import relationship, declared_attr
from sqlalchemy import (
  Index,
  text,
  Column,
  Enum,
  Date,
  String,
  Text,
  Float,
  Integer,
  LargeBinary,
  ForeignKey,
  Boolean,
  Numeric,
  Time,
  JSON,
  DateTime,
  UniqueConstraint,
  CheckConstraint,
)

from database_api import BaseEntity
from api.rate_limit import BaseRateLimitCounter
from .enum import UserRole, OrderStatus, OrderType, ScheduleType, ScheduleItemUserType, EuronicsStatus, RaeStatus


class Mail(BaseEntity):
  # Email nate da richieste pubbliche, fuori dal perimetro delle company.
  __tablename__ = 'mail'

  origin = Column(String)
  recipient = Column(String, nullable=False)
  subject = Column(String, nullable=False)
  content = Column(Text, nullable=False)


class BaseItalcoEntity(BaseEntity):
  # Entità isolate per company: il filtro in lettura e il timbro in scrittura
  # vivono in database/events.py e agiscono su questa base, non sulle singole classi.
  __abstract__ = True

  company_id = Column(Integer, ForeignKey('company.id'), nullable=False)

  @declared_attr
  def company(cls):
    return relationship('Company')


class Company(BaseEntity):
  __tablename__ = 'company'

  name = Column(String, nullable=False)
  # Modulo RAEE dell'attività: spento di default, lo accende il super admin.
  # È un interruttore solo, non una preferenza grafica: quando è False le
  # pagine rae spariscono dal frontend e gli endpoint rae rispondono ko.
  rae = Column(Boolean, nullable=False, default=False, server_default='false')

  # Pianificazione automatica degli ordini dell'attività: spenta di default,
  # la accende il super admin dalla gestione della company. Come 'rae' è un
  # semplice interruttore per attività.
  automatic_planning = Column(Boolean, nullable=False, default=False, server_default='false')

  # Pagamento automatico (abbonamento Stripe): lo abilita il super admin per
  # l'attività, poi è l'admin a sottoscrivere e gestire il piano dalla pagina
  # di configurazione. Il flag dice solo "può farlo"; lo stato dell'abbonamento
  # vive su CompanySubscription.
  automatic_payment = Column(Boolean, nullable=False, default=False, server_default='false')
  # Prezzo mensile dell'abbonamento di questa attività, in centesimi: lo decide
  # il super admin insieme al flag. NULL = non ancora definito, e senza prezzo
  # l'admin non può sottoscrivere.
  subscription_price_cents = Column(Integer)
  # Blocco manuale deciso dal super admin: gli utenti dell'attività non possono più
  # usare il gestionale. Un admin con pagamento automatico e senza abbonamento in
  # corso può sbloccarsi pagando (vedi _apply_subscription).
  blocked = Column(Boolean, nullable=False, default=False, server_default='false')

  # Dati legali dell'attività, stampati nei PDF al posto dei valori un tempo
  # scritti a mano nei template. A DB restano tutti nullable: l'unico vincolo
  # NOT NULL di company è name, e l'obbligatorietà (legal_name/address/city
  # sempre, rae_registration solo col modulo RAEE acceso) la impone l'endpoint,
  # come già fa per name. tax_code e logo sono opzionali anche lì.
  # rae_registration (iscrizione Albo Gestori Ambientali) è dell'attività, una
  # sola; il luogo di raggruppamento invece vive su RaeDisposalPlace perché una
  # company può averne N.
  logo = Column(String)
  legal_name = Column(String)
  vat_number = Column(String)
  tax_code = Column(String)
  address = Column(String)
  city = Column(String)
  rae_registration = Column(String)

  # Orario di apertura e chiusura dell'attività: la finestra in cui l'attività
  # lavora, non quella di un singolo veicolo. Nullable come il resto
  # dell'anagrafica, l'obbligatorietà la impone l'endpoint.
  activity_start_time = Column(Time)
  activity_end_time = Column(Time)


class CompanySubscription(BaseEntity):
  # Abbonamento Stripe dell'attività, una riga per company. Tabella a parte e
  # fuori dal filtro tenant (BaseEntity, come Mail): il webhook di Stripe non
  # ha una sessione utente, ritrova la company da customer/subscription id. Gli
  # id Stripe non passano da Company.to_dict(), che finisce nel login di tutti.
  __tablename__ = 'company_subscription'

  company_id = Column(Integer, ForeignKey('company.id'), nullable=False, unique=True)
  stripe_customer_id = Column(String, unique=True)
  stripe_subscription_id = Column(String, unique=True)
  # Stato così com'è su Stripe (active, trialing, past_due, canceled, ...);
  # 'none' finché l'attività non ha mai sottoscritto.
  status = Column(String, nullable=False, default='none', server_default='none')
  current_period_end = Column(DateTime)
  cancel_at_period_end = Column(Boolean, nullable=False, default=False, server_default='false')
  # Istante (UTC) a cui lo stato sopra era certamente vero su Stripe: la creazione
  # dell'ultimo evento applicato o l'inizio dell'ultima lettura diretta. Un evento
  # più vecchio non lo sovrascrive; una lettura recente evita di richiamare Stripe.
  synced_at = Column(DateTime)


class StripeEvent(BaseEntity):
  # Eventi webhook già elaborati: Stripe consegna "almeno una volta", lo stesso
  # evento può arrivare due volte (o rientrare dopo un timeout).
  __tablename__ = 'stripe_event'

  event_id = Column(String, nullable=False, unique=True)


class TermsAcceptance(BaseItalcoEntity):
  # Prova dell'accettazione dei Termini d'uso: l'admin accetta i termini e approva
  # a parte le clausole vessatorie (artt. 1341-1342 c.c.). Una riga per ogni
  # accettazione, mai modificata: la data è created_at, la versione quella dei
  # termini pubblicati su /termini al momento del click.
  __tablename__ = 'terms_acceptance'

  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
  terms_version = Column(String, nullable=False)
  ip = Column(String)
  specific_clauses_approved = Column(Boolean, nullable=False, default=True, server_default='true')


class User(BaseItalcoEntity):
  __tablename__ = 'user'

  # Unico override del vincolo: NULL = utente fuori da ogni company (super admin).
  company_id = Column(Integer, ForeignKey('company.id'), nullable=True)

  password = Column(String)
  role = Column(Enum(UserRole), nullable=False)
  nickname = Column(String, unique=True, nullable=False)
  customer_group_id = Column(Integer, ForeignKey('customer_group.id'), nullable=True)

  # Pianificazione automatica del punto vendita: significativa solo per
  # role == Customer, impostabile solo se l'attività ha già il flag gemello
  # su Company acceso. Nasce true, come chiesto: quando un'attività accende
  # la pianificazione automatica, i suoi punti vendita partono tutti abilitati.
  automatic_planning = Column(Boolean, nullable=False, default=True, server_default='true')

  rae_product = relationship('RaeProduct', back_populates='user')
  customer_group = relationship('CustomerGroup', back_populates='user')
  delivery_user_info = relationship('DeliveryUserInfo', back_populates='user')
  customer_user_info = relationship('CustomerUserInfo', back_populates='user')
  service_user = relationship('ServiceUser', back_populates='user', cascade='all, delete-orphan')
  customer_rule = relationship('CustomerRule', back_populates='user', cascade='all, delete-orphan')
  collection_point = relationship('CollectionPoint', back_populates='user', cascade='all, delete-orphan')

  def format_user(self, role: UserRole = None):
    # Il super admin che opera in una company vede i dati come un admin.
    if role in [UserRole.ADMIN, UserRole.SUPER_ADMIN]:
      hidden = {'password'}
      return {key: value for key, value in self.to_dict().items() if key not in hidden}
    else:
      return {'id': self.id, 'nickname': self.nickname, 'role': self.role.value}


class UserSession(BaseEntity):
  __tablename__ = 'user_session'

  user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=False)
  token_hash = Column(String, nullable=False, unique=True, index=True)
  expires_at = Column(DateTime(timezone=True), nullable=False)
  revoked = Column(Boolean, default=False, nullable=False)
  rotated_at = Column(DateTime(timezone=True))
  family_id = Column(String, nullable=False, index=True)


class RateLimitCounter(BaseRateLimitCounter):
  __tablename__ = 'rate_limit_counter'


class DeliveryUserInfo(BaseItalcoEntity):
  __tablename__ = 'delivery_user_info'
  # Una sola scheda per utente: chi la legge ne prende una, e con due righe
  # l'app mostrerebbe a caso quella vuota (vedi migrazione 059).
  __table_args__ = (UniqueConstraint('user_id', name='uq_delivery_user_info_user_id'),)

  lat = Column(Numeric(11, 8))
  lon = Column(Numeric(11, 8))
  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
  # Un utente delivery sta su un solo veicolo; un veicolo ne raccoglie molti.
  # NULL = utente non ancora assegnato a nessun veicolo.
  transport_id = Column(Integer, ForeignKey('transport.id'), nullable=True)

  user = relationship('User', back_populates='delivery_user_info')
  transport = relationship('Transport', back_populates='delivery_user_info')


class DeliveryCoverageEntry(BaseItalcoEntity):
  """Schedulazione settimanale della copertura corrieri: non più legata a un
  utente delivery, ma a un giorno della settimana con un veicolo, una fascia
  oraria e i CAP coperti in quel blocco. Più blocchi sullo stesso giorno sono
  normali, anche con la stessa fascia oraria, purché su veicoli diversi: lo
  stesso veicolo non può avere due fasce sovrapposte nello stesso giorno
  (vincolo applicato in end_points/delivery_coverage._has_overlapping_entry,
  non a livello di DB). La pagina a calendario proietta questi blocchi sulla
  settimana corrente (e su quella successiva).
  """

  __tablename__ = 'delivery_coverage_entry'

  # Lunedì = 0 ... Domenica = 6, la stessa convenzione di Constraint e
  # CustomerRule (date.weekday()).
  day_of_week = Column(Integer, nullable=False)
  start_time = Column(Time, nullable=False)
  end_time = Column(Time, nullable=False)
  transport_id = Column(Integer, ForeignKey('transport.id'), nullable=False, index=True)
  # Modalità alternativa al CAP: zona disegnata sulla mappa, lista di [lat, lon].
  # Un blocco ha o dei caps o un polygon (validato in end_points/delivery_coverage.py).
  polygon = Column(JSON, nullable=True)
  # Area che accetta precarichi: un ordine di quest'area ha come fasce solo
  # quelle dei giorni in cui il borderò dello stesso veicolo passa già dagli
  # stessi punti di ritiro, quel giorno (ordine normale) o, per i punti
  # precaricati, il giorno prima (precarico) (vedi
  # _passes_same_pickup_points in end_points/delivery_coverage.py).
  accepts_preloads = Column(Boolean, nullable=False, default=False, server_default='false')

  transport = relationship('Transport')
  caps = relationship('DeliveryCoverageCap', back_populates='entry', cascade='all, delete-orphan')


class DeliveryCoverageCap(BaseItalcoEntity):
  __tablename__ = 'delivery_coverage_cap'
  # Un CAP può comparire una sola volta nello stesso blocco: due righe uguali
  # non aggiungerebbero informazione.
  __table_args__ = (UniqueConstraint('entry_id', 'cap', name='uq_delivery_coverage_cap'),)

  entry_id = Column(Integer, ForeignKey('delivery_coverage_entry.id'), nullable=False, index=True)
  cap = Column(String, nullable=False)

  entry = relationship('DeliveryCoverageEntry', back_populates='caps')


class CustomerUserInfo(BaseItalcoEntity):
  __tablename__ = 'customer_user_info'
  # Come DeliveryUserInfo: una sola scheda anagrafica per punto vendita.
  __table_args__ = (UniqueConstraint('user_id', name='uq_customer_user_info_user_id'),)

  city = Column(String)
  email = Column(String)
  address = Column(String)
  tax_code = Column(String)
  rae_code = Column(String)
  import_code = Column(String)
  company_name = Column(String)
  # Nome con cui il punto vendita si riconosce in filtri e select (migrato dal
  # nickname). Le esportazioni usano company_name, la Ragione Sociale.
  name = Column(String)
  # Mail dedicata alle notifiche degli ordini, in aggiunta a email.
  notification_email = Column(String)
  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)

  user = relationship('User', back_populates='customer_user_info')


class CustomerGroup(BaseItalcoEntity):
  __tablename__ = 'customer_group'

  name = Column(String, nullable=False)

  user = relationship('User', back_populates='customer_group')


class Transport(BaseItalcoEntity):
  __tablename__ = 'transport'

  # Indirizzo di partenza del veicolo, scelto con lo stesso autocomplete degli
  # altri indirizzi: il cap non è più la località scelta a mano da una lista
  # chiusa, lo ricava l'autocomplete dall'indirizzo.
  address = Column(String)
  cap = Column(String)
  name = Column(String, nullable=False)
  plate = Column(String, nullable=False)

  delivery_user_info = relationship('DeliveryUserInfo', back_populates='transport')
  schedule = relationship('Schedule', back_populates='transport')
  product = relationship('Product', foreign_keys='Product.transport_id', back_populates='transport')
  release_product = relationship(
    'Product', foreign_keys='Product.release_transport_id', back_populates='release_transport'
  )


class Order(BaseItalcoEntity):
  __tablename__ = 'order'

  status = Column(Enum(OrderStatus), nullable=False, default=OrderStatus.ACQUIRED)
  type = Column(Enum(OrderType), nullable=False)
  addressee = Column(String, nullable=False)
  address = Column(String, nullable=False)
  cap = Column(String, nullable=False)
  dpc = Column(Date, nullable=False)
  drc = Column(Date, nullable=False)
  # Fascia oraria assegnata automaticamente dalla copertura corrieri quando
  # il cliente sceglie la dpc: vedi assign_delivery_slot in delivery_coverage.py.
  delivery_slot_start = Column(Time)
  delivery_slot_end = Column(Time)
  # Il veicolo che ha preso l'ordine: scelto con la fascia (resolve_delivery_entry)
  # e usato dalla pianificazione, cosi' capienza e borderò parlano dello stesso
  # veicolo. NULL per gli ordini senza fascia.
  delivery_transport_id = Column(Integer, ForeignKey('transport.id'), nullable=True, index=True)
  # Ordine precaricato: i prodotti si ritirano il giorno prima della consegna,
  # quindi nelle aree che accettano precarichi conta anche il passaggio dai
  # punti di ritiro del giorno precedente.
  preloaded = Column(Boolean, nullable=False, default=False, server_default='false')
  # Posizione esatta dell'indirizzo scelto dal menu Google (o indicata sulla
  # mappa): chi ce l'ha non passa dal geocoding. NULL per import e indirizzi
  # scritti a mano. Non lat/lon: in GET /order/<id> sono la posizione del corriere.
  address_lat = Column(Float)
  address_lon = Column(Float)
  anomaly = Column(Boolean, default=False)
  delay = Column(Boolean, default=False)
  confirmed = Column(Boolean, default=False)
  version = Column(Integer, nullable=False, default=0, server_default='0')

  floor = Column(Integer)
  elevator = Column(Boolean)
  addressee_contact = Column(String)
  booking_date = Column(Date)
  confirmation_date = Column(Date)
  completion_date = Column(Date)
  customer_note = Column(String)
  operator_note = Column(String)
  motivation = Column(String)
  signature = Column(LargeBinary)
  mark = Column(Float)

  external_link = Column(String)
  external_id = Column(String)
  external_status = Column(Enum(EuronicsStatus))

  rae_product = relationship('RaeProduct', back_populates='order')
  schedule_item_order = relationship('ScheduleItemOrder', back_populates='order')
  photo = relationship('Photo', back_populates='order', cascade='all, delete-orphan')
  product = relationship('Product', back_populates='order', cascade='all, delete-orphan')
  histories = relationship('History', back_populates='order', cascade='all, delete-orphan')


class OrderTrackingToken(BaseItalcoEntity):
  __tablename__ = 'order_tracking_token'
  __table_args__ = (UniqueConstraint('token_hash', name='uq_order_tracking_token_token_hash'),)

  order_id = Column(Integer, ForeignKey('order.id', ondelete='CASCADE'), nullable=False)
  token_hash = Column(String, nullable=False)
  expires_at = Column(DateTime(timezone=True), nullable=False)


class History(BaseItalcoEntity):
  __tablename__ = 'history'

  status = Column(JSON, nullable=False)
  order_id = Column(Integer, ForeignKey('order.id'), nullable=False)

  order = relationship('Order', back_populates='histories')


class Schedule(BaseItalcoEntity):
  """Il borderò di giornata di un veicolo.

  Gli utenti delivery non sono più agganciati qui: stanno sul veicolo
  (DeliveryUserInfo.transport_id), e il borderò li eredita passando da
  transport_id. Chi guida quel veicolo quel giorno guida quel borderò.
  """

  __tablename__ = 'schedule'
  # Chiave con cui la pagina dei borderò sceglie gli ultimi N dell'attività:
  # senza questo indice quella scelta scansiona tutto l'archivio (migration 055).
  __table_args__ = (Index('ix_schedule_company_id_created_at', 'company_id', text('created_at DESC')),)

  date = Column(Date, nullable=False)
  transport_id = Column(Integer, ForeignKey('transport.id'), nullable=False)
  # Luogo di smaltimento RAEE del borderò: lo sceglie l'operatore quando il
  # borderò contiene ordini con prodotti RAE, e lo smaltimento lo eredita da
  # qui invece di richiederlo di nuovo. Nullable: i borderò senza RAE non lo
  # valorizzano; l'obbligatorietà condizionata la impone l'endpoint.
  rae_disposal_place_id = Column(Integer, ForeignKey('rae_disposal_place.id'))
  # Controllo di versione come sull'ordine, ma incrementato a mano da
  # update_schedule: le modifiche a voci e corrieri non toccano la riga del
  # borderò, quindi un listener before_update non scatterebbe.
  version = Column(Integer, nullable=False, default=0, server_default='0')

  transport = relationship('Transport', back_populates='schedule')
  rae_disposal_place = relationship('RaeDisposalPlace')
  schedule_item = relationship('ScheduleItem', back_populates='schedule')
  schedule_item_user = relationship('ScheduleItemUser', back_populates='schedule')


class ScheduleItem(BaseItalcoEntity):
  __tablename__ = 'schedule_item'

  index = Column(Integer)
  completed = Column(Boolean, default=False)
  end_time_slot = Column(Time)
  start_time_slot = Column(Time)
  operation_type = Column(Enum(ScheduleType))
  schedule_id = Column(ForeignKey('schedule.id'), nullable=False, index=True)

  schedule = relationship('Schedule', back_populates='schedule_item')
  schedule_item_order = relationship('ScheduleItemOrder', back_populates='schedule_item')
  schedule_item_collection_point = relationship('ScheduleItemCollectionPoint', back_populates='schedule_item')
  schedule_item_activity = relationship('ScheduleItemActivity', back_populates='schedule_item')


class ScheduleItemOrder(BaseItalcoEntity):
  __tablename__ = 'schedule_item_order'

  order_id = Column(ForeignKey('order.id'), nullable=False)
  schedule_item_id = Column(ForeignKey('schedule_item.id'), nullable=False, index=True)

  order = relationship('Order', back_populates='schedule_item_order')
  schedule_item = relationship('ScheduleItem', back_populates='schedule_item_order')


class ScheduleItemCollectionPoint(BaseItalcoEntity):
  __tablename__ = 'schedule_item_collection_point'

  schedule_item_id = Column(ForeignKey('schedule_item.id'), nullable=False, index=True)
  collection_point_id = Column(ForeignKey('collection_point.id'), nullable=False)

  schedule_item = relationship('ScheduleItem', back_populates='schedule_item_collection_point')
  collection_point = relationship('CollectionPoint', back_populates='schedule_item_collection_point')


class ScheduleItemActivity(BaseItalcoEntity):
  """Attività libera o contrattempo inserita nel borderò (pausa, rifornimento, guasto...).

  Non è legata a un ordine né a un punto di ritiro: i dati stanno qui. La durata
  è in minuti e vale 0 quando l'operatore non la imposta; l'indirizzo è opzionale
  e il CAP, se l'autocomplete lo ricava, serve alla mappa come ripiego.
  """

  __tablename__ = 'schedule_item_activity'
  __table_args__ = (CheckConstraint('duration_minutes >= 0', name='ck_schedule_item_activity_duration'),)

  title = Column(String, nullable=False)
  note = Column(String)
  address = Column(String)
  cap = Column(String)
  duration_minutes = Column(Integer, nullable=False, default=0, server_default='0')
  schedule_item_id = Column(ForeignKey('schedule_item.id'), nullable=False, index=True)

  schedule_item = relationship('ScheduleItem', back_populates='schedule_item_activity')


class ScheduleItemUser(BaseItalcoEntity):
  """Traccia chi tiene il controllo della posizione condivisa di un borderò.

  Ogni riga è un evento (Opening/Change/Closing): l'utente che tiene la
  posizione in un dato momento è quello dell'ultimo evento non di chiusura.
  """

  __tablename__ = 'schedule_item_user'

  type = Column(Enum(ScheduleItemUserType), nullable=False)
  schedule_id = Column(ForeignKey('schedule.id'), nullable=False)
  user_id = Column(ForeignKey('user.id'), nullable=False)

  schedule = relationship('Schedule', back_populates='schedule_item_user')
  user = relationship('User')


class Photo(BaseItalcoEntity):
  __tablename__ = 'photo'

  link = Column(String, nullable=False)
  order_id = Column(Integer, ForeignKey('order.id'), nullable=False)

  order = relationship('Order', back_populates='photo')


class CollectionPoint(BaseItalcoEntity):
  __tablename__ = 'collection_point'

  opening_time = Column(Time)
  closing_time = Column(Time)
  cap = Column(String, nullable=False)
  name = Column(String, nullable=False)
  address = Column(String, nullable=False)
  # Coordinate dell'indirizzo, salvate quando il punto viene creato/modificato
  # (o alla prima lettura, per i punti che non le hanno): la lista dei punti
  # non deve geocodificare a ogni richiesta.
  lat = Column(Float)
  lon = Column(Float)
  # Punto che ammette il precarico: nelle aree che accettano precarichi i suoi
  # prodotti si ritirano il giorno prima della consegna (vedi
  # end_points/schedule/preload.py). Un prodotto con un altro punto di ritiro
  # non precaricato si ritira normalmente.
  preloaded = Column(Boolean, nullable=False, default=False, server_default='false')
  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
  # Voce del catalogo "Punti di Ritiro" (indirizzo condiviso fra i clienti). Il punto
  # resta del cliente (nome, orari, precarico); indirizzo/CAP/coordinate seguono il catalogo.
  pickup_point_id = Column(Integer, ForeignKey('pickup_point.id'), nullable=True, index=True)

  user = relationship('User', back_populates='collection_point')
  pickup_point = relationship('PickupPoint', back_populates='collection_point')
  schedule_item_collection_point = relationship('ScheduleItemCollectionPoint', back_populates='collection_point')
  product = relationship('Product', foreign_keys='Product.collection_point_id', back_populates='collection_point')
  release_product = relationship(
    'Product', foreign_keys='Product.release_collection_point_id', back_populates='release_collection_point'
  )
  preload_areas = relationship(
    'CollectionPointPreloadArea', back_populates='collection_point', cascade='all, delete-orphan'
  )


class PickupPoint(BaseItalcoEntity):
  """Catalogo unificato dei punti di ritiro.

  Piu' clienti ritirano allo stesso indirizzo: invece di duplicarlo, i loro
  CollectionPoint puntano alla stessa voce del catalogo.
  """

  __tablename__ = 'pickup_point'

  name = Column(String, nullable=False)
  address = Column(String, nullable=False)
  cap = Column(String, nullable=False)
  lat = Column(Float)
  lon = Column(Float)

  collection_point = relationship('CollectionPoint', back_populates='pickup_point')


class CollectionPointPreloadArea(BaseItalcoEntity):
  """Area in cui un punto di ritiro viene precaricato.

  Per punto di ritiro, non per zona di copertura: la stessa zona puo' essere da
  precaricare per un punto e non per un altro. L'area e' un insieme di CAP, un
  poligono disegnato sulla mappa, o entrambi (basta che l'indirizzo cada in
  uno). Un punto senza aree usa `accepts_preloads` della zona di copertura
  (vedi end_points/schedule/preload.py).
  """

  __tablename__ = 'collection_point_preload_area'

  collection_point_id = Column(Integer, ForeignKey('collection_point.id'), nullable=False, index=True)
  name = Column(String)
  # Lista di CAP (stringhe) e/o poligono [[lat, lon], ...], come DeliveryCoverageEntry.
  caps = Column(JSON, nullable=False, default=list)
  polygon = Column(JSON, nullable=True)

  collection_point = relationship('CollectionPoint', back_populates='preload_areas')


class Service(BaseItalcoEntity):
  __tablename__ = 'service'

  duration = Column(Integer)
  description = Column(String)
  max_services = Column(Integer)
  name = Column(String, nullable=False)
  type = Column(Enum(OrderType), nullable=False)
  professional = Column(Boolean, default=False)

  service_user = relationship('ServiceUser', back_populates='service')


class ServiceUser(BaseItalcoEntity):
  __tablename__ = 'service_user'
  __table_args__ = (UniqueConstraint('service_id', 'user_id', name='uq_service_user_service_user'),)

  code = Column(String)
  price = Column(Float, nullable=False)
  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
  service_id = Column(Integer, ForeignKey('service.id'), nullable=False)

  user = relationship('User', back_populates='service_user')
  service = relationship('Service', back_populates='service_user')
  product = relationship('Product', back_populates='service_user')


class Product(BaseItalcoEntity):
  __tablename__ = 'product'

  name = Column(String, nullable=False)
  collected = Column(Boolean, nullable=False, default=False, server_default='false')
  order_id = Column(Integer, ForeignKey('order.id'), nullable=False, index=True)
  transport_id = Column(Integer, ForeignKey('transport.id'), nullable=True)
  rae_product_id = Column(Integer, ForeignKey('rae_product.id'), nullable=True)
  service_user_id = Column(Integer, ForeignKey('service_user.id'), nullable=False)
  release_transport_id = Column(Integer, ForeignKey('transport.id'), nullable=True)
  collection_point_id = Column(Integer, ForeignKey('collection_point.id'), nullable=True)
  release_collection_point_id = Column(Integer, ForeignKey('collection_point.id'), nullable=True)

  order = relationship('Order', back_populates='product')
  rae_product = relationship('RaeProduct', back_populates='product')
  service_user = relationship('ServiceUser', back_populates='product')
  transport = relationship('Transport', foreign_keys=[transport_id], back_populates='product')
  collection_point = relationship('CollectionPoint', foreign_keys=[collection_point_id], back_populates='product')
  release_transport = relationship('Transport', foreign_keys=[release_transport_id], back_populates='release_product')
  release_collection_point = relationship(
    'CollectionPoint', foreign_keys=[release_collection_point_id], back_populates='release_product'
  )


class RaeProduct(BaseItalcoEntity):
  __tablename__ = 'rae_product'

  number = Column(Integer)
  emission_date = Column(DateTime)
  dtr_date = Column(Date)
  quantity = Column(Integer, default=1)
  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)
  order_id = Column(Integer, ForeignKey('order.id'), nullable=False)
  disposal_id = Column(Integer, ForeignKey('disposal.id'), nullable=True)
  status = Column(Enum(RaeStatus), nullable=False, default=RaeStatus.GENERATED)
  rae_product_group_id = Column(Integer, ForeignKey('rae_product_group.id'), nullable=False)

  user = relationship('User', back_populates='rae_product')
  order = relationship('Order', back_populates='rae_product')
  product = relationship('Product', back_populates='rae_product')
  disposal = relationship('Disposal', back_populates='rae_products')
  rae_product_group = relationship('RaeProductGroup', back_populates='rae_product')
  dtr_documents = relationship('DtrDocument', back_populates='rae_product', cascade='all, delete-orphan')


class DtrDocument(BaseEntity):
  __tablename__ = 'dtr_document'

  link = Column(String, nullable=False)
  rae_product_id = Column(Integer, ForeignKey('rae_product.id'), nullable=True)

  rae_product = relationship('RaeProduct', back_populates='dtr_documents')


class RaeProductGroup(BaseItalcoEntity):
  __tablename__ = 'rae_product_group'

  name = Column(String, nullable=False)
  cer_code = Column(Integer, nullable=False)
  group_code = Column(String, nullable=False)

  rae_product = relationship('RaeProduct', back_populates='rae_product_group')


class GeographicZone(BaseItalcoEntity):
  __tablename__ = 'geographic_zone'

  name = Column(String, nullable=False)

  constraints = relationship('Constraint', back_populates='zone', cascade='all, delete-orphan')
  geographic_codes = relationship('GeographicCode', back_populates='zone', cascade='all, delete-orphan')


class GeographicCode(BaseItalcoEntity):
  __tablename__ = 'geographic_code'

  zone_id = Column(Integer, ForeignKey('geographic_zone.id'), nullable=False)
  code = Column(String, nullable=False)
  type = Column(Boolean, nullable=False)

  zone = relationship('GeographicZone', back_populates='geographic_codes')


class Constraint(BaseItalcoEntity):
  __tablename__ = 'constraints'

  zone_id = Column(Integer, ForeignKey('geographic_zone.id'), nullable=False)
  day_of_week = Column(Integer, nullable=False)
  max_orders = Column(Integer, nullable=False)

  zone = relationship('GeographicZone', back_populates='constraints')


class CustomerRule(BaseItalcoEntity):
  __tablename__ = 'customer_rule'

  day_of_week = Column(Integer, nullable=False)
  max_orders = Column(Integer, nullable=False)
  user_id = Column(Integer, ForeignKey('user.id'), nullable=False)

  user = relationship('User', back_populates='customer_rule')


class Chatty(BaseEntity):
  __tablename__ = 'chatty'

  thread_id = Column(String, nullable=False)
  # Chi ha aperto la conversazione: solo lui puo' rileggerla o continuarla.
  # Nullable per i thread nati prima della colonna, che restano senza
  # proprietario e quindi non piu' accessibili.
  user_id = Column(Integer, ForeignKey('user.id', ondelete='CASCADE'), nullable=True, index=True)


class Carrier(BaseEntity):
  __tablename__ = 'carrier'

  company_name = Column(String)
  address = Column(String)
  fiscal_code = Column(String)
  vat_number = Column(String)
  authorization_code = Column(String)
  authorization_date = Column(String)

  disposals = relationship('Disposal', back_populates='carrier')


class CollectionCenter(BaseEntity):
  __tablename__ = 'collection_center'

  company_name = Column(String)
  address = Column(String)
  fiscal_code = Column(String)
  vat_number = Column(String)
  authorization_code = Column(String)
  authorization_date = Column(String)

  disposals = relationship('Disposal', back_populates='collection_center')


class RaeDisposalPlace(BaseItalcoEntity):
  __tablename__ = 'rae_disposal_place'

  # Il luogo di raggruppamento RAEE, un tempo unico su company: ora per riga,
  # perché un'attività può raccogliere i RAEE in più sedi e lo smaltimento
  # sceglie quella usata. Nullable a DB come le altre anagrafiche legali:
  # l'obbligatorietà la impone l'endpoint. L'iscrizione all'Albo Gestori
  # Ambientali resta invece su company (rae_registration), una per attività.
  name = Column(String)
  rae_grouping_place = Column(String)

  disposals = relationship('Disposal', back_populates='rae_disposal_place')


class Disposal(BaseItalcoEntity):
  __tablename__ = 'disposal'

  date = Column(Date)
  code = Column(String)
  weight = Column(Float)

  carrier_id = Column(Integer, ForeignKey('carrier.id'), nullable=False)
  collection_center_id = Column(Integer, ForeignKey('collection_center.id'), nullable=False)
  rae_disposal_place_id = Column(Integer, ForeignKey('rae_disposal_place.id'), nullable=False)

  carrier = relationship('Carrier', back_populates='disposals')
  rae_products = relationship('RaeProduct', back_populates='disposal')
  collection_center = relationship('CollectionCenter', back_populates='disposals')
  rae_disposal_place = relationship('RaeDisposalPlace', back_populates='disposals')
  fir_first_documents = relationship('FirFirstDocument', back_populates='disposal', cascade='all, delete-orphan')
  fir_fourth_documents = relationship('FirFourthDocument', back_populates='disposal', cascade='all, delete-orphan')


class FirFirstDocument(BaseEntity):
  __tablename__ = 'fir_first_document'

  link = Column(String, nullable=False)
  disposal_id = Column(Integer, ForeignKey('disposal.id'), nullable=False, unique=True)

  disposal = relationship('Disposal', back_populates='fir_first_documents')


class FirFourthDocument(BaseEntity):
  __tablename__ = 'fir_fourth_document'

  link = Column(String, nullable=False)
  disposal_id = Column(Integer, ForeignKey('disposal.id'), nullable=False, unique=True)

  disposal = relationship('Disposal', back_populates='fir_fourth_documents')
