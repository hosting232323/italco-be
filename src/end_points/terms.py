from flask import Blueprint, request

from database_api import Session
from database_api.operations import create

from . import flask_session_authentication
from ..database.enum import UserRole
from ..database.schema import TermsAcceptance


terms_bp = Blueprint('terms_bp', __name__)

# Versione dei Termini pubblicati su /termini (la "Data di ultima modifica" di
# hubstra-fe, src/views/TermsOfUse.vue). Va cambiata insieme al testo: chi ha
# accettato una versione diversa da questa deve accettare di nuovo.
TERMS_VERSION = '2026-11-27'


def has_accepted_current_terms() -> bool:
  # Dentro lo scope della richiesta: il filtro tenant limita già alla company.
  with Session() as session:
    return (
      session.query(TermsAcceptance.id).filter_by(terms_version=TERMS_VERSION, specific_clauses_approved=True).first()
      is not None
    )


# L'accettazione è dell'attività: un admin che accede a un'attività bloccata
# deve poterla dare comunque, come il resto degli endpoint che servono a uscirne.
@terms_bp.route('', methods=['GET'])
@flask_session_authentication([UserRole.ADMIN], blocked_allowed=True)
def get_terms_status(_):
  return {'status': 'ok', 'version': TERMS_VERSION, 'accepted': has_accepted_current_terms()}


@terms_bp.route('', methods=['POST'])
@flask_session_authentication([UserRole.ADMIN], blocked_allowed=True)
def accept_terms(user):
  data = request.get_json(silent=True) or {}
  # Due spunte distinte, entrambe obbligatorie: l'approvazione specifica delle
  # clausole non può essere implicita nell'accettazione dei termini.
  if data.get('terms') is not True or data.get('specific_clauses') is not True:
    return {'status': 'ko', 'message': 'Accetta i Termini e approva specificamente le clausole indicate'}
  # La versione la decide il server: il client conferma solo quella che ha mostrato.
  if data.get('version') != TERMS_VERSION:
    return {'status': 'ko', 'message': 'I Termini sono stati aggiornati: ricarica la pagina e riprova'}

  create(TermsAcceptance, {'user_id': user.id, 'terms_version': TERMS_VERSION, 'specific_clauses_approved': True})
  return {'status': 'ok', 'version': TERMS_VERSION, 'accepted': True}
