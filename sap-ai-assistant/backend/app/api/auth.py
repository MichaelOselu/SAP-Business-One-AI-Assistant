"""Login, current-user dependency, permission checks and user admin."""
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.core import security

router = APIRouter(prefix="/api/auth", tags=["Auth"])

_FAILS: dict[str, list[float]] = {}
MAX_FAILS, LOCK_SECONDS = 5, 60


def get_store(request: Request):
    return request.app.state.store


async def current_user(request: Request) -> dict:
    header = request.headers.get("authorization", "")

    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "Login required.", headers={"WWW-Authenticate": "Bearer"})

    try:
        claims = security.decode_token(header[7:].strip())
    except security.TokenError as exc:
        raise HTTPException(401, str(exc), headers={"WWW-Authenticate": "Bearer"})

    user = await get_store(request).get_user(claims["sub"])

    if user is None or not user["active"]:
        raise HTTPException(401, "Account not found or disabled.")

    # Role comes from the database, not the token, so a demotion applies immediately.
    return {"username": user["username"], "role": user["role"]}


def require(permission: str):
    async def dependency(user: dict = Depends(current_user)) -> dict:
        if not security.has_permission(user["role"], permission):
            raise HTTPException(403, "Your role does not permit this action.")
        return user
    return dependency


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class NewUser(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$")
    password: str = Field(min_length=10, max_length=256)
    role: str


def _recent_fails(username: str) -> list[float]:
    cutoff = time.time() - LOCK_SECONDS
    _FAILS[username] = [t for t in _FAILS.get(username, []) if t > cutoff]
    return _FAILS[username]


@router.post("/login")
async def login(body: LoginRequest, request: Request):
    store = get_store(request)
    name = body.username.strip()

    if len(_recent_fails(name)) >= MAX_FAILS:
        await store.audit(name, "login_locked", ok=False)
        raise HTTPException(429, f"Too many failed attempts. Try again in {LOCK_SECONDS} seconds.")

    user = await store.get_user(name)
    # Verify even for unknown users so response time does not reveal which names exist.
    stored = user["password_hash"] if user else security.hash_password("x")
    valid = security.verify_password(body.password, stored) and user is not None and user["active"]

    if not valid:
        _FAILS[name].append(time.time())
        await store.audit(name, "login_failed", ok=False)
        raise HTTPException(401, "Invalid username or password.")

    _FAILS.pop(name, None)
    await store.audit(name, "login")
    token = security.create_token(user["username"], user["role"])

    return {"access_token": token, "token_type": "bearer", "username": user["username"], "role": user["role"],
            "permissions": sorted(security.permissions_for(user["role"]))}


@router.get("/me")
async def me(user: dict = Depends(current_user)):
    return {**user, "permissions": sorted(security.permissions_for(user["role"]))}


@router.get("/users")
async def list_users(request: Request, user: dict = Depends(require(security.USERS_MANAGE))):
    return {"users": await get_store(request).list_users()}


@router.post("/users", status_code=201)
async def create_user(body: NewUser, request: Request, admin: dict = Depends(require(security.USERS_MANAGE))):
    if body.role not in security.ROLES:
        raise HTTPException(422, f"Role must be one of {list(security.ROLES)}.")

    store = get_store(request)
    if await store.get_user(body.username):
        raise HTTPException(409, "That username already exists.")

    await store.create_user(body.username, security.hash_password(body.password), body.role)
    await store.audit(admin["username"], "user_created", body.username, {"role": body.role})
    return {"username": body.username, "role": body.role}


class UserState(BaseModel):
    active: bool


@router.patch("/users/{username}")
async def set_user_state(username: str, body: UserState, request: Request,
                         admin: dict = Depends(require(security.USERS_MANAGE))):
    store = get_store(request)
    if username == admin["username"]:
        raise HTTPException(409, "You cannot disable your own account.")
    if await store.get_user(username) is None:
        raise HTTPException(404, "User not found.")
    await store.set_user_active(username, body.active)
    await store.audit(admin["username"], "user_enabled" if body.active else "user_disabled", username)
    return {"username": username, "active": body.active}
