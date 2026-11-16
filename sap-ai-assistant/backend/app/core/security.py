"""Authentication, roles and permissions (standard library only).

Passwords: PBKDF2-HMAC-SHA256 with a per-user salt.
Tokens:    HS256 JWT signed with settings.JWT_SECRET.
"""
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time

from app.core.config import settings

log = logging.getLogger(__name__)

_PBKDF2_ROUNDS = 240_000

# ----------------------------------------------------------------------
# Roles and permissions
# ----------------------------------------------------------------------
READ = "read"
ANALYTICS = "analytics"
# Rights are granted per CATEGORY of document (see services/documents.py).
PROPOSE_SALES, APPROVE_SALES = "propose:sales", "approve:sales"
PROPOSE_PURCHASING, APPROVE_PURCHASING = "propose:purchasing", "approve:purchasing"
PROPOSE_INVENTORY, APPROVE_INVENTORY = "propose:inventory", "approve:inventory"
PROPOSE_FINANCE, APPROVE_FINANCE = "propose:finance", "approve:finance"
PROPOSE_MASTERDATA, APPROVE_MASTERDATA = "propose:masterdata", "approve:masterdata"
PROPOSE_ANY = "propose:any"                 # gates the propose_* tools; the category is checked per call
# Backwards-compatible names
PROPOSE_PO, APPROVE_PO = PROPOSE_PURCHASING, APPROVE_PURCHASING
PROPOSE_TRANSFER, APPROVE_TRANSFER = PROPOSE_INVENTORY, APPROVE_INVENTORY
AUDIT_VIEW = "audit:view"
USERS_MANAGE = "users:manage"
BUDGETS_MANAGE = "budgets:manage"

CATEGORY_PROPOSE = {"sales": PROPOSE_SALES, "purchasing": PROPOSE_PURCHASING, "inventory": PROPOSE_INVENTORY,
                    "finance": PROPOSE_FINANCE, "masterdata": PROPOSE_MASTERDATA}
CATEGORY_APPROVE = {"sales": APPROVE_SALES, "purchasing": APPROVE_PURCHASING, "inventory": APPROVE_INVENTORY,
                    "finance": APPROVE_FINANCE, "masterdata": APPROVE_MASTERDATA}
ALL_APPROVE = frozenset(CATEGORY_APPROVE.values())

_BASE = {READ, ANALYTICS}
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({READ}),
    "analyst": frozenset(_BASE),
    "sales": frozenset(_BASE | {PROPOSE_ANY, PROPOSE_SALES, APPROVE_SALES}),
    "buyer": frozenset(_BASE | {PROPOSE_ANY, PROPOSE_PURCHASING, APPROVE_PURCHASING, PROPOSE_INVENTORY}),
    "warehouse": frozenset(_BASE | {PROPOSE_ANY, PROPOSE_INVENTORY, APPROVE_INVENTORY}),
    "accountant": frozenset(_BASE | {PROPOSE_ANY, PROPOSE_FINANCE, APPROVE_FINANCE, BUDGETS_MANAGE}),
    "admin": frozenset(_BASE | {PROPOSE_ANY, AUDIT_VIEW, USERS_MANAGE, BUDGETS_MANAGE, *CATEGORY_PROPOSE.values(), *CATEGORY_APPROVE.values()}),
}

ROLES = tuple(ROLE_PERMISSIONS)


def permissions_for(role: str) -> frozenset[str]:
    return ROLE_PERMISSIONS.get(role, frozenset())


def has_permission(role: str, permission: str | None) -> bool:
    return permission is None or permission in permissions_for(role)


# ----------------------------------------------------------------------
# Passwords
# ----------------------------------------------------------------------
def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ROUNDS)
    return f"pbkdf2${_PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, rounds, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex), int(rounds)
        )
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


# ----------------------------------------------------------------------
# Tokens (HS256 JWT)
# ----------------------------------------------------------------------
_secret_cache: bytes | None = None


def _secret() -> bytes:
    global _secret_cache

    if _secret_cache is None:
        if settings.JWT_SECRET:
            _secret_cache = settings.JWT_SECRET.encode()
        else:
            _secret_cache = secrets.token_bytes(32)
            log.warning(
                "JWT_SECRET is not set: using a random secret. "
                "Logins will be invalidated on every restart."
            )

    return _secret_cache


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def create_token(username: str, role: str, *, expires_minutes: int | None = None) -> str:
    now = int(time.time())
    payload = {
        "sub": username,
        "role": role,
        "iat": now,
        "exp": now + 60 * (expires_minutes or settings.JWT_EXPIRE_MINUTES),
    }
    header = {"alg": "HS256", "typ": "JWT"}
    signing = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(payload).encode())}"
    sig = hmac.new(_secret(), signing.encode(), hashlib.sha256).digest()
    return f"{signing}.{_b64(sig)}"


class TokenError(Exception):
    pass


def decode_token(token: str) -> dict:
    try:
        head_b64, payload_b64, sig_b64 = token.split(".")
        header = json.loads(_unb64(head_b64))
    except Exception as exc:
        raise TokenError("Malformed token") from exc

    if header.get("alg") != "HS256":       # never accept 'none' or other algorithms
        raise TokenError("Unsupported token algorithm")

    expected = hmac.new(
        _secret(), f"{head_b64}.{payload_b64}".encode(), hashlib.sha256
    ).digest()

    if not hmac.compare_digest(expected, _unb64(sig_b64)):
        raise TokenError("Bad token signature")

    try:
        payload = json.loads(_unb64(payload_b64))
    except Exception as exc:
        raise TokenError("Malformed token payload") from exc

    if payload.get("exp", 0) < time.time():
        raise TokenError("Token expired")

    if payload.get("role") not in ROLE_PERMISSIONS:
        raise TokenError("Unknown role")

    return payload
