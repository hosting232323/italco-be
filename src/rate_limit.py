from contextlib import contextmanager

from api.rate_limit import build_rate_limit
from database_api import Session, scope as db_scope

from .database.schema import RateLimitCounter


@contextmanager
def unscoped_session():
  with db_scope(company_id=None), Session() as session:
    yield session


limiter = build_rate_limit(RateLimitCounter, unscoped_session)
