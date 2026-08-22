"""Signup, login and per-user workspace.

Deliberately small. Accounts exist so approvals have an accountable identity
and so each person's incidents and actions are attributable — the audit trail's
value depends on "who approved this" having a real answer.

Passwords are hashed with Argon2id, the current password-hashing standard.
The plaintext never reaches the database, a log line or an event payload.
Sessions are stateless JWTs, so a restarted API does not sign every operator
out mid-incident.

`role` is not decoration: the policy gate names the role required to authorise
each exception, and `record_decision` refuses an approver whose role does not
match.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from email_validator import EmailNotValidError, validate_email
from sqlalchemy import select

from app.config import settings
from app.db.models import User, UserActivity
from app.db.session import session_scope
from app.logging_setup import log_event

_hasher = PasswordHasher()

# Roles the policy gate can require. `viewer` can see everything and authorise
# nothing, which is the right default for a demo audience.
VALID_ROLES = (
    "procurement_manager",
    "plant_manager",
    "operations_manager",
    "viewer",
)

MIN_PASSWORD_LENGTH = 8


class AuthError(RuntimeError):
    """Signup or login failed. The message is safe to show a user."""


def _normalise_email(email: str) -> str:
    """Validate and canonicalise an address, or reject it."""
    try:
        return validate_email(email, check_deliverability=False).normalized.lower()
    except EmailNotValidError as exc:
        raise AuthError(f"invalid email address: {exc}") from exc


def signup(
    email: str, password: str, *, full_name: str = "", role: str = "procurement_manager"
) -> dict[str, Any]:
    """Create an account.

    Raises:
        AuthError: invalid email, weak password, unknown role, or an address
            already registered.
    """
    email = _normalise_email(email)

    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(
            f"password must be at least {MIN_PASSWORD_LENGTH} characters"
        )
    if role not in VALID_ROLES:
        raise AuthError(f"role must be one of: {', '.join(VALID_ROLES)}")

    with session_scope() as session:
        if session.scalars(select(User).where(User.email == email)).first():
            # Deliberately explicit. This is an internal operations tool, not a
            # public service where address enumeration is a concern.
            raise AuthError(f"an account already exists for {email}")

        user = User(
            id=f"USR-{uuid.uuid4().hex[:10]}",
            email=email,
            password_hash=_hasher.hash(password),
            full_name=full_name.strip(),
            role=role,
        )
        session.add(user)
        session.flush()
        user_id = user.id

        session.add(UserActivity(
            user_id=user_id, action="account.created", detail={"role": role}
        ))

    log_event(
        "system", "Auth", f"account created for {email}",
        data={"user_id": user_id, "role": role},
    )
    return {"user_id": user_id, "email": email, "role": role, "full_name": full_name}


def login(email: str, password: str) -> dict[str, Any]:
    """Verify credentials and issue a session token.

    Raises:
        AuthError: on any credential failure, with a single generic message so
            a wrong password and an unknown address are indistinguishable.
    """
    email = _normalise_email(email)
    generic = AuthError("email or password is incorrect")

    with session_scope() as session:
        user = session.scalars(select(User).where(User.email == email)).first()
        if user is None:
            raise generic
        try:
            _hasher.verify(user.password_hash, password)
        except (VerifyMismatchError, InvalidHashError) as exc:
            raise generic from exc

        # Argon2 parameters change over time; rehash when they have.
        if _hasher.check_needs_rehash(user.password_hash):
            user.password_hash = _hasher.hash(password)

        user.last_login_at = datetime.now(UTC)
        payload = {
            "user_id": user.id, "email": user.email, "role": user.role,
            "full_name": user.full_name,
        }
        session.add(UserActivity(user_id=user.id, action="account.login", detail={}))

    token = issue_token(payload)
    log_event("system", "Auth", f"{email} signed in", data={"role": payload["role"]})
    return {**payload, "token": token}


def issue_token(payload: dict[str, Any]) -> str:
    """Sign a session token carrying identity and role."""
    now = datetime.now(UTC)
    return jwt.encode(
        {
            **payload,
            "iat": now,
            "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )


def verify_token(token: str) -> dict[str, Any]:
    """Decode a session token.

    Raises:
        AuthError: expired or invalid.
    """
    try:
        return jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("session expired; sign in again") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("invalid session token") from exc


def get_user(user_id: str) -> dict[str, Any] | None:
    """Return an account without its password hash."""
    with session_scope() as session:
        user = session.get(User, user_id)
        if user is None:
            return None
        return {
            "user_id": user.id, "email": user.email, "role": user.role,
            "full_name": user.full_name,
            "created_at": user.created_at.isoformat(),
            "last_login_at": (
                user.last_login_at.isoformat() if user.last_login_at else None
            ),
        }


def workspace(user_id: str, limit: int = 50) -> dict[str, Any]:
    """What this account has done — the per-user record the brief requires."""
    from app.db import repo

    with session_scope() as session:
        activity = session.scalars(
            select(UserActivity)
            .where(UserActivity.user_id == user_id)
            .order_by(UserActivity.created_at.desc())
            .limit(limit)
        ).all()
        entries = [
            {
                "action": a.action,
                "incident_id": a.incident_id,
                "detail": a.detail,
                "at": a.created_at.isoformat(),
            }
            for a in activity
        ]

    return {
        "user": get_user(user_id),
        "incidents": repo.list_incidents(user_id=user_id, limit=limit),
        "activity": entries,
    }


def record_activity(
    user_id: str, action: str, *, incident_id: str | None = None, **detail: Any
) -> None:
    """Attribute an action to an account."""
    with session_scope() as session:
        session.add(UserActivity(
            user_id=user_id, action=action, incident_id=incident_id, detail=detail
        ))
