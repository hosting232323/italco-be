from datetime import date

from sqlalchemy.orm import joinedload
from database_api import Session, scope, current_scope

from .schema import Company, TermsAcceptance, User


def get_user_by_nickname(nickname: str) -> User | None:
  # Lookup di autenticazione, e unico punto in cui il nickname viene risolto:
  # deve vedere tutti gli utenti, super admin compreso, che per definizione non
  # appartiene ad alcuna company. Va quindi eseguito fuori scope.
  # joinedload: l'utente esce detached dalla sessione e la company va letta dopo.
  with scope(company_id=None), Session() as session:
    return session.query(User).options(joinedload(User.company)).filter(User.nickname == nickname).first()


def get_user_by_id_unscoped(user_id: int) -> User | None:
  """Lookup globale per access/refresh, indipendente dal tenant ambientale."""
  with scope(company_id=None), Session() as session:
    return session.query(User).options(joinedload(User.company)).filter(User.id == user_id).first()


def get_active_company() -> Company | None:
  """Company su cui si sta operando, letta dallo scope della richiesta.

  Serve ai template PDF, che stampano i dati legali dell'attività: come
  is_rae_enabled legge il tenant dallo scope e usa una sessione propria, così
  chi genera il documento non deve trascinarsi la company lungo ogni firma.
  """
  company_id = current_scope().get('company_id')
  if not company_id:
    return None

  with Session() as session:
    return session.get(Company, company_id)


def is_rae_enabled(company_id: int = None) -> bool:
  """Modulo RAEE dell'attività su cui si sta operando.

  company_id esplicito solo dove lo scope non è ancora aperto (il decoratore di
  sessione lo risolve prima di entrarci); altrove si legge dallo scope, così i
  controlli in profondità non devono trascinarsi il tenant lungo ogni firma.
  Senza company attiva non c'è modulo da accendere: False.
  """
  if company_id is None:
    company_id = current_scope().get('company_id')
  if not company_id:
    return False

  # Company non è un'entità con tenant, nessun filtro da schivare: la sessione
  # propria serve solo a non dipendere da quella del chiamante.
  with Session() as session:
    company: Company = session.get(Company, company_id)
    return bool(company and company.rae)


def is_automatic_planning_enabled(company_id: int = None) -> bool:
  """Pianificazione automatica degli ordini dell'attività su cui si sta operando.

  Stessa logica di is_rae_enabled: tenant dallo scope quando non passato,
  sessione propria, e senza company attiva non c'è nulla da accendere.
  """
  if company_id is None:
    company_id = current_scope().get('company_id')
  if not company_id:
    return False

  with Session() as session:
    company: Company = session.get(Company, company_id)
    return bool(company and company.automatic_planning)


def is_automatic_payment_enabled(company_id: int = None) -> bool:
  """Pagamento automatico (abbonamento) abilitato dal super admin per l'attività.

  Stessa logica di is_automatic_planning_enabled.
  """
  if company_id is None:
    company_id = current_scope().get('company_id')
  if not company_id:
    return False

  with Session() as session:
    company: Company = session.get(Company, company_id)
    return bool(company and company.automatic_payment)


def is_company_blocked(company_id: int = None) -> bool:
  """Attività bloccata a mano dal super admin. Stessa logica di is_automatic_planning_enabled."""
  if company_id is None:
    company_id = current_scope().get('company_id')
  if not company_id:
    return False

  with Session() as session:
    company: Company = session.get(Company, company_id)
    return bool(company and company.blocked)


# Versione dei Termini pubblicati su /termini (la "Data di ultima modifica" di
# hubstra-fe, src/views/TermsOfUse.vue). Va cambiata insieme al testo, e su
# hubstra-fe va messo il tag git `terms-<versione>` sul commit che la pubblica:
# è la copia che prova cosa ha accettato chi ha una riga in terms_acceptance.
# Chi ha accettato una versione diversa da questa deve accettare di nuovo.
TERMS_VERSION = '2026-12-01'
# Da quando la nuova versione blocca gli admin che non l'hanno accettata: prima di
# questa data, chi ha già accettato una versione precedente può chiudere la finestra
# e continua con quella (§18 dei Termini: 30 giorni di preavviso). Va spostata in
# avanti di almeno 30 giorni ogni volta che si cambia TERMS_VERSION. Chi non ha mai
# accettato nulla è bloccato comunque: non ha una versione precedente a cui appoggiarsi.
TERMS_EFFECTIVE_DATE = date(2026, 12, 1)


def has_accepted_current_terms(company_id: int = None) -> bool:
  """L'attività ha approvato la versione corrente dei Termini. Stessa logica di is_company_blocked."""
  if company_id is None:
    company_id = current_scope().get('company_id')
  if not company_id:
    return False

  with Session() as session:
    return (
      session.query(TermsAcceptance.id)
      .filter_by(company_id=company_id, terms_version=TERMS_VERSION, specific_clauses_approved=True)
      .first()
      is not None
    )


def terms_block_required(company_id: int = None) -> bool:
  """Il backend deve fermare gli admin dell'attività: versione corrente non accettata e già in vigore."""
  if has_accepted_current_terms(company_id):
    return False
  if date.today() >= TERMS_EFFECTIVE_DATE:
    return True

  if company_id is None:
    company_id = current_scope().get('company_id')
  with Session() as session:
    return (
      session.query(TermsAcceptance.id).filter_by(company_id=company_id, specific_clauses_approved=True).first() is None
    )
