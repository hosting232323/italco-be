import os
import re
import json

from datetime import datetime

from api.users.security import hash_password
from flask import Blueprint, request, send_from_directory

from sqlalchemy import desc

from . import flask_session_authentication
from .. import STATIC_FOLDER
from ..database.enum import UserRole
from ..database.schema import Company, User
from ..database.queries import get_user_by_nickname
from .rae.disposal_place import (
  count_rae_disposal_places,
  create_rae_disposal_place,
  delete_rae_disposal_place,
  get_rae_disposal_places,
  update_rae_disposal_place,
)
from .subscription import has_billing_subscription, push_price_to_stripe, stripe_errors
from .subscription.plans import MIN_PRICE_CENTS, is_valid_price
from .users.session import create_jwt_token
from database_api import Session, scope, current_scope
from database_api.operations import create, get_by_id, update
from api.storage import get_full_path
from api.storage.files import validate_files, IMAGE_EXTENSIONS
from api.storage.utils import guess_extension, get_base_file_path
from api.storage.session import SessionWithStorage


company_bp = Blueprint('company_bp', __name__)


# Cartella dei loghi aziendali, sotto STATIC_FOLDER come le foto degli ordini.
LOGO_SUBFOLDER = 'company-logos'

# Dati legali dell'attività stampati nei PDF (oggi il DDT RAEE). A DB sono tutti
# nullable: qui vive il vincolo, come già per 'name'. legal_name/vat_number/
# address/city sono sempre obbligatori; rae_registration (iscrizione Albo
# Gestori Ambientali) lo diventa solo col modulo RAEE acceso, perché compare
# unicamente nel DDT RAEE. Il luogo di raggruppamento non è qui: vive su
# RaeDisposalPlace perché una company può averne N. tax_code e logo opzionali.
ALWAYS_REQUIRED_LEGAL = ('legal_name', 'vat_number', 'address', 'city')
RAE_REQUIRED_LEGAL = ('rae_registration',)
LEGAL_FIELDS = ALWAYS_REQUIRED_LEGAL + RAE_REQUIRED_LEGAL + ('tax_code',)

# Orario di apertura e chiusura dell'attività. Come i dati legali sta tutto
# sulla company; a differenza loro è facoltativo, ma se si compila un estremo
# va compilato anche l'altro, altrimenti la finestra non è una finestra.
ACTIVITY_TIME_FIELDS = ('activity_start_time', 'activity_end_time')

# Destinatari delle mail di anomalia: li imposta solo il super admin, sono parte del
# contratto con l'attività e non dell'anagrafica.
ANOMALY_EMAILS_MAX = 10
EMAIL_PATTERN = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')

# Campi che l'admin modifica dalla pagina di configurazione: anagrafica e dati
# legali (iscrizione Albo compresa). Moduli e prezzo restano del super admin.
ADMIN_FIELDS = ('name',) + LEGAL_FIELDS

LEGAL_LABELS = {
  'legal_name': 'Ragione sociale',
  'vat_number': 'Partita IVA',
  'address': 'Indirizzo sede legale',
  'city': 'Città',
  'rae_registration': 'Estremi iscrizione Albo Gestori Ambientali',
}

RAE_WITHOUT_REGISTRATION_ERROR = (
  "Inserisci gli estremi di iscrizione all'Albo Gestori Ambientali prima di attivare il modulo"
)
RAE_WITHOUT_PLACE_ERROR = 'Configura almeno un luogo di smaltimento RAEE prima di attivare il modulo'
ACTIVITY_TIME_INCOMPLETE_ERROR = "Inserisci sia l'orario di inizio sia quello di fine attività"
ACTIVITY_TIME_INVALID_ERROR = 'Orario di inizio o fine attività non valido (formato HH:MM)'
ACTIVITY_TIME_ORDER_ERROR = "L'orario di fine attività deve essere successivo a quello di inizio"


def _payload() -> dict:
  """Body della richiesta, dal campo 'data' del FormData quando c'è il logo,
  altrimenti dal JSON."""
  data = request.form.get('data')
  if isinstance(data, str):
    return json.loads(data)
  return request.get_json(silent=True) or {}


def _clean_legal(payload: dict, *, only_present: bool) -> dict:
  fields = [field for field in LEGAL_FIELDS if field in payload] if only_present else LEGAL_FIELDS
  return {field: ((payload.get(field) or '').strip() or None) for field in fields}


def _clean_activity_times(payload: dict, *, only_present: bool) -> dict:
  fields = [field for field in ACTIVITY_TIME_FIELDS if field in payload] if only_present else ACTIVITY_TIME_FIELDS
  return {field: ((payload.get(field) or '').strip() or None) for field in fields}


def _parse_activity_times(times: dict) -> tuple[dict, str | None]:
  """Converte gli orari in oggetti time, o dice cosa non va.

  Il client manda 'HH:MM' da un input type=time; qui diventano time() perché
  la colonna è Time. Chi non manda il campo lo lascia com'è a DB.
  """
  parsed = {}
  for field, value in times.items():
    if value is None:
      parsed[field] = None
      continue
    try:
      parsed[field] = datetime.strptime(value[:5], '%H:%M').time()
    except ValueError:
      return {}, ACTIVITY_TIME_INVALID_ERROR
  return parsed, None


def _activity_times_error(parsed: dict, company: Company = None) -> str | None:
  def resolve(field):
    return parsed[field] if field in parsed else getattr(company, field, None)

  start, end = resolve('activity_start_time'), resolve('activity_end_time')
  if bool(start) != bool(end):
    return ACTIVITY_TIME_INCOMPLETE_ERROR
  if start and end and end <= start:
    return ACTIVITY_TIME_ORDER_ERROR
  return None


def _legal_error(legal: dict, rae: bool) -> str | None:
  required = set(ALWAYS_REQUIRED_LEGAL) | (set(RAE_REQUIRED_LEGAL) if rae else set())
  missing = [
    LEGAL_LABELS[field]
    for field in ALWAYS_REQUIRED_LEGAL + RAE_REQUIRED_LEGAL
    # In creazione i campi ci sono tutti; in modifica si valida solo ciò che
    # arriva, così un rename non deve rispedire l'anagrafica intera.
    if field in required and field in legal and not legal[field]
  ]
  if missing:
    return f'Campi obbligatori mancanti: {", ".join(missing)}'
  return None


def _clean_notification_settings(payload: dict, *, only_present: bool) -> tuple[dict, str | None]:
  """Destinatari delle mail di anomalia. Lista vuota = nessun indirizzo dell'attività."""
  settings = {}
  if not only_present or 'anomaly_emails' in payload:
    emails = payload.get('anomaly_emails') or []
    if not isinstance(emails, list) or not all(isinstance(email, str) for email in emails):
      return {}, 'Le email di anomalia devono essere una lista'
    emails = [email.strip() for email in emails if email.strip()]
    if len(emails) > ANOMALY_EMAILS_MAX or not all(EMAIL_PATTERN.match(email) for email in emails):
      return {}, f'Le email di anomalia devono essere indirizzi validi, al massimo {ANOMALY_EMAILS_MAX}'
    settings['anomaly_emails'] = emails or None
  return settings, None


def _price_error(payload: dict) -> str | None:
  price = payload.get('subscription_price_cents')
  if price is None:
    return None
  if not is_valid_price(price):
    return f"Il prezzo dell'abbonamento deve essere di almeno {MIN_PRICE_CENTS} centesimi"
  return None


def _payment_error(company: Company, payload: dict) -> str | None:
  """Flag e prezzo del pagamento automatico non possono contraddire Stripe.

  Spegnere il flag con un abbonamento che addebita chiuderebbe la pagina (e il
  portale) a chi sta ancora pagando: prima va disdetto. Qui si controlla soltanto:
  il prezzo nuovo va su Stripe dopo tutte le validazioni (vedi _update_company)."""
  if payload.get('automatic_payment') is False and company.automatic_payment and has_billing_subscription(company.id):
    return 'Abbonamento attivo: va prima disdetto (anche a fine periodo) per spegnere il pagamento automatico'

  price = payload.get('subscription_price_cents')
  if _price_changes(company, payload) and price is None and has_billing_subscription(company.id):
    return 'Con un abbonamento attivo il prezzo non si può togliere: va cambiato con un nuovo importo'
  return None


def _price_changes(company: Company, payload: dict) -> bool:
  return (
    'subscription_price_cents' in payload and payload['subscription_price_cents'] != company.subscription_price_cents
  )


def _store_logo(company_id: int, uploaded_file, session: SessionWithStorage) -> str:
  filename = f'{company_id}{guess_extension(uploaded_file.mimetype)}'
  stored_path = session.upload(uploaded_file, filename, STATIC_FOLDER, subfolder=LOGO_SUBFOLDER)
  return get_base_file_path('company/logo') + os.path.basename(stored_path)


# tenant_required=False: sono gli unici endpoint raggiungibili da un super admin
# che non ha ancora scelto una company.
@company_bp.route('', methods=['GET'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def get_companies(_):
  return {'status': 'ok', 'companies': [company.to_dict() for company in query_companies()]}


def query_companies() -> list[Company]:
  with Session() as session:
    return session.query(Company).order_by(desc(Company.created_at)).all()


@company_bp.route('', methods=['POST'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def create_company(_):
  error = validate_files(request.files.values(), IMAGE_EXTENSIONS)
  if error:
    return {'status': 'ko', 'message': error}

  payload = _payload()
  name = (payload.get('name') or '').strip()
  if not name:
    return {'status': 'ko', 'message': 'Nome obbligatorio'}

  admin_nickname = (payload.get('admin_nickname') or '').strip()
  admin_password = (payload.get('admin_password') or '').strip()
  if not admin_nickname:
    return {'status': 'ko', 'message': 'Nickname admin obbligatorio'}
  if not admin_password:
    return {'status': 'ko', 'message': 'Password admin obbligatoria'}

  if get_user_by_nickname(admin_nickname):
    return {'status': 'ko', 'message': 'Nickname già in uso'}

  # bool() esplicito: dal client il flag può arrivare assente, ed è il caso
  # normale di un'attività appena creata. Il modulo RAEE nasce spento, e così
  # la pianificazione automatica degli ordini.
  rae = bool(payload.get('rae'))
  automatic_planning = bool(payload.get('automatic_planning'))
  automatic_payment = bool(payload.get('automatic_payment'))
  price_error = _price_error(payload)
  if price_error:
    return {'status': 'ko', 'message': price_error}
  legal = _clean_legal(payload, only_present=False)
  legal_error = _legal_error(legal, rae)
  if legal_error:
    return {'status': 'ko', 'message': legal_error}

  activity_times, time_error = _parse_activity_times(_clean_activity_times(payload, only_present=False))
  time_error = time_error or _activity_times_error(activity_times)
  if time_error:
    return {'status': 'ko', 'message': time_error}
  notification_settings, notification_error = _clean_notification_settings(payload, only_present=False)
  if notification_error:
    return {'status': 'ko', 'message': notification_error}
  # Una company appena creata non può ancora avere un luogo di smaltimento
  # (ci vuole il suo id): con rae=true in creazione il modulo si accenderebbe
  # senza che nessun luogo esista.
  if rae:
    return {'status': 'ko', 'message': RAE_WITHOUT_PLACE_ERROR}

  company = create(
    Company,
    {
      'name': name,
      'rae': rae,
      'automatic_planning': automatic_planning,
      'automatic_payment': automatic_payment,
      'subscription_price_cents': payload.get('subscription_price_cents'),
      **legal,
      **activity_times,
      **notification_settings,
    },
  )

  # Crea l'admin nella company appena nata usando lo scope tenant
  # così il listener set_company_on_insert timbra automaticamente la company_id.
  with scope(company_id=company.id):
    create(
      User,
      {
        'role': UserRole.ADMIN,
        'nickname': admin_nickname,
        'password': hash_password(admin_password),
      },
    )

  logo_file = request.files.get('logo')
  if logo_file:
    with SessionWithStorage() as session:
      link = _store_logo(company.id, logo_file, session)
      update(get_by_id(Company, company.id, session=session), {'logo': link}, session=session)
      session.commit()
    company = get_by_id(Company, company.id)

  return {'status': 'ok', 'company': company.to_dict()}


@company_bp.route('<id>', methods=['PUT'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def update_company(_, id):
  return _update_company(int(id), restricted=False)


@company_bp.route('<id>/block', methods=['PUT'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def block_company(_, id):
  """Blocco manuale: gli utenti dell'attività restano fuori finché il super admin
  non la sblocca (o, con pagamento automatico, finché l'admin non paga)."""
  blocked = (request.get_json(silent=True) or {}).get('blocked')
  if not isinstance(blocked, bool):
    return {'status': 'ko', 'message': 'Il flag di blocco deve essere booleano'}

  company: Company = get_by_id(Company, int(id))
  if not company:
    return {'status': 'ko', 'message': 'Company non trovata'}

  update(company, {'blocked': blocked})
  return {'status': 'ok', 'company': get_by_id(Company, int(id)).to_dict()}


@company_bp.route('me', methods=['GET'])
@flask_session_authentication([UserRole.ADMIN], blocked_allowed=True)
def get_my_company(_):
  return {'status': 'ok', 'company': get_by_id(Company, current_scope()['company_id']).to_dict()}


@company_bp.route('me/status', methods=['GET'])
@flask_session_authentication(blocked_allowed=True)
def get_my_company_status(_):
  """Stato aggiornato della propria attività, per qualunque ruolo: il frontend ne
  tiene una copia salvata (dal login) e, davanti a un blocco, la rilegge da qui
  per accorgersi di uno sblocco avvenuto nel frattempo."""
  return {'status': 'ok', 'company': get_by_id(Company, current_scope()['company_id']).to_dict()}


@company_bp.route('me', methods=['PUT'])
@flask_session_authentication([UserRole.ADMIN])
def update_my_company(_):
  return _update_company(current_scope()['company_id'], restricted=True)


@stripe_errors
def _update_company(company_id: int, restricted: bool):
  error = validate_files(request.files.values(), IMAGE_EXTENSIONS)
  if error:
    return {'status': 'ko', 'message': error}

  payload = _payload()
  if restricted:
    # Un admin non accende moduli né fissa il prezzo: quello che non è anagrafica
    # viene ignorato, non rifiutato.
    payload = {key: value for key, value in payload.items() if key in ADMIN_FIELDS}
  name = (payload.get('name') or '').strip()
  if not name:
    return {'status': 'ko', 'message': 'Nome obbligatorio'}
  if 'rae' in payload and not isinstance(payload['rae'], bool):
    return {'status': 'ko', 'message': 'Il flag RAEE deve essere booleano'}
  if 'automatic_planning' in payload and not isinstance(payload['automatic_planning'], bool):
    return {'status': 'ko', 'message': 'Il flag di pianificazione automatica deve essere booleano'}
  if 'automatic_payment' in payload and not isinstance(payload['automatic_payment'], bool):
    return {'status': 'ko', 'message': 'Il flag di pagamento automatico deve essere booleano'}
  price_error = _price_error(payload)
  if price_error:
    return {'status': 'ko', 'message': price_error}

  logo_file = request.files.get('logo')

  # Update and serialize the company in the same transaction, so both the
  # response and the next list read reflect the persisted database row.
  with SessionWithStorage() as session:
    company: Company = get_by_id(Company, company_id, session=session)
    if not company:
      return {'status': 'ko', 'message': 'Company non trovata'}

    notification_settings, notification_error = _clean_notification_settings(payload, only_present=True)
    if notification_error:
      return {'status': 'ko', 'message': notification_error}

    payment_error = _payment_error(company, payload)
    if payment_error:
      return {'status': 'ko', 'message': payment_error}

    rae = payload['rae'] if 'rae' in payload else company.rae
    legal = _clean_legal(payload, only_present=True)
    legal_error = _legal_error(legal, rae)
    if legal_error:
      return {'status': 'ko', 'message': legal_error}

    activity_times, time_error = _parse_activity_times(_clean_activity_times(payload, only_present=True))
    time_error = time_error or _activity_times_error(activity_times, company)
    if time_error:
      return {'status': 'ko', 'message': time_error}
    if rae:
      # Il modulo si accende solo con l'iscrizione all'Albo compilata (payload
      # o valore già su company) e almeno un luogo di raggruppamento: in
      # modifica _legal_error valida solo i campi che arrivano, quindi qui va
      # ricontrollato il valore effettivo.
      registration = legal['rae_registration'] if 'rae_registration' in legal else company.rae_registration
      if not registration:
        return {'status': 'ko', 'message': RAE_WITHOUT_REGISTRATION_ERROR}
      if count_rae_disposal_places(company_id) == 0:
        return {'status': 'ko', 'message': RAE_WITHOUT_PLACE_ERROR}

    changes = {'name': name, **legal, **activity_times, **notification_settings}
    if 'rae' in payload:
      changes['rae'] = payload['rae']
    if 'automatic_planning' in payload:
      changes['automatic_planning'] = payload['automatic_planning']
    if 'automatic_payment' in payload:
      changes['automatic_payment'] = payload['automatic_payment']
    if 'subscription_price_cents' in payload:
      changes['subscription_price_cents'] = payload['subscription_price_cents']
    if logo_file:
      changes['logo'] = _store_logo(company_id, logo_file, session)

    # Per ultimo prima del salvataggio: se una validazione rifiuta, Stripe non è
    # stato toccato; se Stripe rifiuta, il DB resta col prezzo di prima.
    if _price_changes(company, payload) and payload['subscription_price_cents'] is not None:
      push_price_to_stripe(company_id, payload['subscription_price_cents'])

    update(company, changes, session=session)
    session.commit()
    response_company = get_by_id(Company, company_id, session=session).to_dict()

  return {'status': 'ok', 'company': response_company}


@company_bp.route('logo/<filename>', methods=['GET'])
@flask_session_authentication([UserRole.ADMIN], tenant_required=False, allow_query_token=True)
def serve_company_logo(user, filename):
  # I file si chiamano <company_id>.<ext>: un admin vede solo il logo della sua attività.
  if user.role != UserRole.SUPER_ADMIN and os.path.splitext(filename)[0] != str(user.company_id):
    return {'status': 'forbidden', 'message': "Logo di un'altra attività"}, 403
  return send_from_directory(get_full_path(STATIC_FOLDER, LOGO_SUBFOLDER), filename)


@company_bp.route('<company_id>/rae-disposal-place', methods=['GET'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def get_company_rae_disposal_places(_, company_id):
  return get_rae_disposal_places(int(company_id))


@company_bp.route('<company_id>/rae-disposal-place', methods=['POST'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def create_company_rae_disposal_place(_, company_id):
  return create_rae_disposal_place(int(company_id), request.json)


@company_bp.route('<company_id>/rae-disposal-place/<id>', methods=['PUT'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def update_company_rae_disposal_place(_, company_id, id):
  return update_rae_disposal_place(int(company_id), int(id), request.json)


@company_bp.route('<company_id>/rae-disposal-place/<id>', methods=['DELETE'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def delete_company_rae_disposal_place(_, company_id, id):
  return delete_rae_disposal_place(int(company_id), int(id))


@company_bp.route('select', methods=['POST'])
@flask_session_authentication([UserRole.SUPER_ADMIN], tenant_required=False)
def select_company(user: User):
  """Cambia la company attiva riemettendo il token.

  Lo scope sta nella sessione, non in un header: così ogni richiesta è
  autodescrittiva e nessun endpoint deve validare di volta in volta che quel
  super admin possa vedere quella company. Il campo si chiama new_token perché
  il client http lo raccoglie da solo, senza logica dedicata.
  """
  company_id = request.json.get('company_id')
  company: Company = get_by_id(Company, int(company_id)) if company_id else None
  if company_id and not company:
    return {'status': 'ko', 'message': 'Company non trovata'}

  return {
    'status': 'ok',
    'company': company.to_dict() if company else None,
    'new_token': create_jwt_token(user, company.id if company else None),
  }
