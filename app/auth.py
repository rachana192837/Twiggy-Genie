"""Sign up, log in, bearer tokens and profiles."""
import hashlib
import hmac
import os
import re
import secrets
import time
from collections import defaultdict, deque

from fastapi import Request

from . import db, profiles
from .errors import TwiggyError

COOKIE = "twiggy_session"
TOKEN_DAYS = {"web": 14, "mcp": 90, "eval": 2}
PROFILE_FIELDS = "id, email, name, city, area, address, lat, lng, diet, allergens, budget"


# --- passwords: scrypt with a random salt per user ------------------------------
def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    return f"{salt.hex()}${_scrypt(password, salt).hex()}"


def check_password(password: str, stored: str) -> bool:
    salt, expected = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)).hex(), expected)


_DUMMY_HASH = hash_password("not a real password")


# --- tokens: random string to the client, only its hash in the database ----------
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_token(user_id, kind: str) -> str:
    token = f"twg_{kind}_{secrets.token_urlsafe(32)}"
    with db.tx() as conn:
        if kind == "mcp":   # one live MCP token per user: making a new one revokes the old
            conn.execute("DELETE FROM access_tokens WHERE user_id = %s AND kind = 'mcp'", (user_id,))
        conn.execute(
            "INSERT INTO access_tokens (token_hash, user_id, kind, expires_at) "
            "VALUES (%s, %s, %s, now() + make_interval(days => %s))",
            (_token_hash(token), user_id, kind, TOKEN_DAYS[kind]),
        )
    return token


def user_for_token(token: str) -> dict | None:
    fields = ", ".join("u." + f for f in PROFILE_FIELDS.split(", "))
    return db.one(
        f"SELECT {fields} FROM access_tokens t JOIN users u ON u.id = t.user_id "
        "WHERE t.token_hash = %s AND t.expires_at > now()",
        (_token_hash(token),),
    )


def revoke_token(token: str) -> None:
    with db.tx() as conn:
        conn.execute("DELETE FROM access_tokens WHERE token_hash = %s", (_token_hash(token),))


def request_token(request: Request) -> str | None:
    """Bearer header (API and MCP clients) or HttpOnly cookie (the web app)."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get(COOKIE)


def current_user(request: Request) -> dict:
    """FastAPI dependency: every private route gets its user from here and nowhere else."""
    token = request_token(request)
    user = user_for_token(token) if token else None
    if not user:
        raise TwiggyError("NOT_LOGGED_IN", "Log in to continue.", 401)
    return user


# --- accounts ---------------------------------------------------------------------
def _clean_budget(budget) -> int | None:
    if budget in (None, "", 0):
        return None
    if int(budget) < 0:
        raise TwiggyError("BAD_BUDGET", "Budget must be a positive number of rupees.", 422)
    return int(budget)


def _insert_user(email, password_hash, name, city, area, address, diet, allergens, budget) -> dict:
    city = profiles.parse_city(city)
    area, lat, lng = profiles.locate(city, area)
    user = db.one(
        f"""INSERT INTO users (email, password_hash, name, city, area, address, lat, lng, diet, allergens, budget)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (email) DO NOTHING RETURNING {PROFILE_FIELDS}""",
        (email, password_hash, name.strip(), city, area, address.strip() or f"{area}, {city}", lat, lng,
         profiles.parse_diet(diet), profiles.parse_allergens(allergens), _clean_budget(budget)),
    )
    if not user:
        raise TwiggyError("EMAIL_TAKEN", "An account with this email already exists. Log in instead.", 409)
    return user


def sign_up(email: str, password: str, name: str, **profile) -> dict:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise TwiggyError("BAD_EMAIL", "Enter a valid email address.", 422)
    if len(password) < 8:
        raise TwiggyError("WEAK_PASSWORD", "Use at least 8 characters for the password.", 422)
    return _insert_user(email, hash_password(password), name, **profile)


def log_in(email: str, password: str) -> dict:
    row = db.one("SELECT id, password_hash FROM users WHERE email = %s", (email.strip().lower(),))
    # Hash even when the email is unknown, so response time does not reveal who has an account.
    ok = check_password(password, row["password_hash"] if row else _DUMMY_HASH)
    if not (row and ok):
        raise TwiggyError("BAD_LOGIN", "That email and password do not match.", 401)
    return row


def create_test_user(diet: str, allergens: list[str], city: str, budget) -> str:
    """POST /api/eval/token: a fresh user on every call, so tests never share a cart."""
    user = _insert_user(None, None, "Test user", city, None, "", diet, allergens, budget)
    return issue_token(user["id"], "eval")


def create_guest() -> dict:
    """"Try it as a guest": a throwaway account, so a visitor can order without filling a form."""
    return _insert_user(None, None, "Guest", "Bengaluru", None, "", "veg", ["peanut"], 500)


def update_profile(user_id, name, city, area, address, diet, allergens, budget) -> dict:
    city = profiles.parse_city(city)
    area, lat, lng = profiles.locate(city, area)
    return db.one(
        f"""UPDATE users SET name = %s, city = %s, area = %s, address = %s, lat = %s, lng = %s,
            diet = %s, allergens = %s, budget = %s WHERE id = %s RETURNING {PROFILE_FIELDS}""",
        (name.strip(), city, area, address.strip() or f"{area}, {city}", lat, lng, profiles.parse_diet(diet),
         profiles.parse_allergens(allergens), _clean_budget(budget), user_id),
    )


# --- a small rate limit for password guessing ---------------------------------------
_attempts: dict[str, deque] = defaultdict(deque)


def rate_limit(key: str, limit: int, window_seconds: int = 60) -> None:
    now = time.monotonic()
    hits = _attempts[key]
    while hits and hits[0] < now - window_seconds:
        hits.popleft()
    if len(hits) >= limit:
        raise TwiggyError("TOO_MANY_REQUESTS", "Too many attempts. Wait a minute and try again.", 429)
    hits.append(now)
