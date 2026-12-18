"""Authentication endpoints.

    POST /auth/signup  create an account (email + password, bcrypt)
    POST /auth/login   OAuth2 password form → JWT access token
                       (also what the Swagger UI Authorize button uses)
    GET  /auth/me      who am I (validates the bearer token)

Signup/login answer 503 while the database is unavailable — auth always
needs Neon, unlike the rest of the backend which degrades gracefully.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core import security as auth_utils
from app.db.repository import create_user, get_user_by_email
from app.db.models import User
from app.routers.deps import get_db, get_current_user
from app.schemas import Token, UserCreate, UserOut

logger = logging.getLogger("auth_api")

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/signup", response_model=UserOut, status_code=201)
def signup(payload: UserCreate, db: Session = Depends(get_db)) -> User:
    """Register a new candidate account."""
    try:
        hashed = auth_utils.hash_password(payload.password)
    except ValueError as exc:
        raise HTTPException(422, str(exc))

    email = payload.email.lower().strip()
    existing = get_user_by_email(db, email)
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "An account with this email already exists.")
    try:
        user = create_user(db, email, hashed, payload.full_name)
        db.flush()
    except IntegrityError as exc:
        # Two concurrent signups for the same email — the unique
        # constraint fired AFTER the pre-check above. That is a 409,
        # not a "database unavailable" 503.
        logger.info("signup race on %s: %s", email, exc)
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "An account with this email already exists.")
    except SQLAlchemyError as exc:
        logger.warning("signup failed: %s", exc)
        raise HTTPException(503, "Database unavailable — try again later.")
    logger.info("New user registered: %s", email)
    return user


@router.post("/login", response_model=Token)
def login(form: OAuth2PasswordRequestForm = Depends(),
          db: Session = Depends(get_db)) -> Token:
    """Email + password (OAuth2 password form) → JWT bearer token.

    In Swagger UI: Authorize → username = email, password = your password.
    """
    try:
        user = get_user_by_email(db, form.username)
    except SQLAlchemyError as exc:
        logger.warning("login failed: %s", exc)
        raise HTTPException(503, "Database unavailable — try again later.")
    invalid = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Incorrect email or password.",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if user is None or not auth_utils.verify_password(form.password,
                                                      user.hashed_password):
        raise invalid
    return Token(access_token=auth_utils.create_access_token(str(user.id)))


@router.get("/me", response_model=UserOut)
def who_am_i(user: User = Depends(get_current_user)) -> User:
    """The authenticated user (validates the bearer token)."""
    return user
