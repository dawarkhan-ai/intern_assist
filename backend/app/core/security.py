"""Authentication: bcrypt password hashing + JWT bearer tokens.

* Hashing uses the ``bcrypt`` library directly (no passlib) — salted,
  cost factor 12, with the 72-byte input limit enforced before hashing.
* Tokens are PyJWT HS256; the payload carries the user id (``sub``) and
  expiry (``exp``). Settings come from ``app.config`` (JWT_SECRET_KEY,
  JWT_ALGORITHM, ACCESS_TOKEN_EXPIRE_MINUTES).
* FastAPI dependencies:
    - ``get_current_user``   strict — anonymous access raises 401
    - ``get_optional_user``  soft — anonymous access yields ``None`` so
      the legacy endpoints keep working; a *provided but invalid* token
      still raises 401.

Every /me endpoint (and the ownership checks on /applications) uses
``get_current_user`` and reads the user id from the verified token — a
client can never address another user's data by supplying an id.
"""

import logging
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jwt.exceptions import InvalidTokenError

from app.core.config import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    JWT_ALGORITHM,
    JWT_SECRET_KEY,
)
from app.db.engine import DatabaseUnavailableError, session_scope
from app.db.repository import get_user_by_id
from app.db.models import User

logger = logging.getLogger("auth")

# The Swagger UI "Authorize" button posts to this endpoint.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)

# bcrypt truncates at 72 bytes; reject longer secrets instead of silently
# truncating them.
_BCRYPT_MAX_BYTES = 72


# ---------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------
def hash_password(password: str) -> str:
    data = password.encode("utf-8")
    if len(data) > _BCRYPT_MAX_BYTES:
        raise ValueError("Password must be at most 72 bytes long.")
    return bcrypt.hashpw(data, bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))
    except ValueError:
        # Malformed hash in the DB (should not happen) — never crash.
        return False


# ---------------------------------------------------------------
# JWT
# ---------------------------------------------------------------
def create_access_token(user_id: str) -> str:
    payload = {
        "sub": user_id,
        "iat": datetime.now(timezone.utc),
        "exp": datetime.now(timezone.utc)
               + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET_KEY, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> str | None:
    """Return the user id from a valid token, else None."""
    try:
        payload = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
    except InvalidTokenError:
        return None
    return payload.get("sub")


# ---------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------
def _lookup_user(user_id: str) -> User | None:
    """Fetch a user by token subject; 503 when Neon is unreachable."""
    try:
        with session_scope() as db:
            return get_user_by_id(db, user_id)
    except DatabaseUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )


def get_current_user(
    token: str | None = Depends(oauth2_scheme),
) -> User:
    """Strict auth dependency — used by every /me endpoint."""
    credentials_error = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated. Obtain a token at /auth/login.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_error
    user_id = decode_access_token(token)
    if not user_id:
        raise credentials_error
    user = _lookup_user(user_id)
    if user is None:
        raise credentials_error
    return user


def get_optional_user(
    token: str | None = Depends(oauth2_scheme),
) -> User | None:
    """Soft auth dependency — used by /applications so the legacy
    anonymous flow keeps working (no token → None, and the database is
    not even touched). A supplied-but-invalid token is rejected with
    401; a valid token whose user cannot be verified (DB down) is 503 —
    silently dropping ownership checks would be unsafe."""
    if not token:
        return None
    user_id = decode_access_token(token)
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = _lookup_user(user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unknown user in token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
