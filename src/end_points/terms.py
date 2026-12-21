from flask import Blueprint, request

from api.rate_limit import client_ip
from database_api.operations import create

from . import flask_session_authentication
from ..database.enum import UserRole
from ..database.queries import TERMS_EFFECTIVE_DATE, TERMS_VERSION, has_accepted_current_terms, terms_block_required
from ..database.schema import TermsAcceptance


terms_bp = Blueprint('terms_bp', __name__)


# L'accettazione è dell'attività: un admin che accede a un'attività bloccata
# deve poterla dare comunque, come il resto degli endpoint che servono a uscirne.
@terms_bp.route('', methods=['GET'])
@flask_session_authentication([UserRole.ADMIN], blocked_allowed=True, terms_exempt=True)
def get_terms_status(_):
  # required: il backend sta già bloccando l'admin; se è False la finestra si può chiudere.
  return {
    'status': 'ok',
    'version': TERMS_VERSION,
    'accepted': has_accepted_current_terms(),
    'required': terms_block_required(),
    'effective_from': TERMS_EFFECTIVE_DATE.isoformat(),
  }


@terms_bp.route('', methods=['POST'])
@flask_session_authentication([UserRole.ADMIN], blocked_allowed=True, terms_exempt=True)
def accept_terms(user):
  data = request.get_json(silent=True) or {}
  # Due spunte distinte, entrambe obbligatorie: l'approvazione specifica delle
  # clausole non può essere implicita nell'accettazione dei termini.
  if data.get('terms') is not True or data.get('specific_clauses') is not True:
    return {'status': 'ko', 'message': 'Accetta i Termini e approva specificamente le clausole indicate'}
  # La versione la decide il server: il client conferma solo quella che ha mostrato.
  if data.get('version') != TERMS_VERSION:
    return {'status': 'ko', 'message': 'I Termini sono stati aggiornati: ricarica la pagina e riprova'}

  create(
    TermsAcceptance,
    {'user_id': user.id, 'terms_version': TERMS_VERSION, 'ip': client_ip(), 'specific_clauses_approved': True},
  )
  return {'status': 'ok', 'version': TERMS_VERSION, 'accepted': True}
