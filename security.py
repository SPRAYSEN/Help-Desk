"""Аутентификация (JWT), хеширование паролей и матрица прав ролей."""
import hashlib
import hmac
import logging
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from db import engine
from models import User

log = logging.getLogger("zip")
DEFAULT_SECRET = "dev-secret-change-me"
SECRET = os.getenv("SECRET", DEFAULT_SECRET)
ITERATIONS = int(os.getenv("PBKDF2_ITERATIONS", "600000"))
MAX_FAILS, LOCK_MINUTES = 5, 5
MIN_PASSWORD = 8

ROLES = ("admin", "stockkeeper", "requester", "accountant")
# Матрица прав. request — создавать потребности; stock — складские операции, резервы, выдача;
# inventory — проводить инвентаризацию; dict — справочники; report — журнал и отчёты; users — учётные записи.
PERMS = {"admin": {"users", "dict", "request", "stock", "inventory", "read", "report"},
         "stockkeeper": {"dict", "request", "stock", "inventory", "read", "report"},
         "requester": {"request", "read"},
         "accountant": {"read", "report"}}


def hash_pw(pw: str) -> str:
    salt = secrets.token_hex(8)
    return f"pbkdf2${ITERATIONS}${salt}${hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), ITERATIONS).hex()}"


def verify_pw(pw: str, stored: str) -> bool:
    """Понимает и новый формат pbkdf2$N$соль$хеш, и прежний соль$хеш (100 000 итераций)."""
    parts = stored.split("$")
    if len(parts) == 4:
        _, iters, salt, digest = parts
    elif len(parts) == 2:
        salt, digest = parts
        iters = 100_000
    else:
        return False
    calc = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), int(iters)).hex()
    return hmac.compare_digest(calc, digest)


def needs_rehash(stored: str) -> bool:
    return not stored.startswith(f"pbkdf2${ITERATIONS}$")


def check_password_strength(pw: str):
    if len(pw) < MIN_PASSWORD:
        raise HTTPException(400, f"Пароль должен быть не короче {MIN_PASSWORD} символов")


def make_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    return jwt.encode({"sub": str(user.id), "iat": now, "exp": now + timedelta(hours=12)}, SECRET, algorithm="HS256")


def authenticate(login: str, password: str) -> dict:
    """Проверка логина/пароля с блокировкой после MAX_FAILS подряд неверных попыток."""
    with Session(engine) as s:
        u = s.scalar(select(User).where(User.login == login).with_for_update())
        if not u or not u.is_active:
            raise HTTPException(401, "Неверный логин или пароль")
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        if u.locked_until and u.locked_until > now:
            raise HTTPException(429, f"Слишком много неудачных попыток. Повторите через {LOCK_MINUTES} мин.")
        if not verify_pw(password, u.password_hash):
            u.failed_attempts += 1
            if u.failed_attempts >= MAX_FAILS:
                u.failed_attempts, u.locked_until = 0, now + timedelta(minutes=LOCK_MINUTES)
            s.commit()  # счётчик попыток должен сохраниться, несмотря на ошибку ниже
            raise HTTPException(401, "Неверный логин или пароль")
        u.failed_attempts, u.locked_until = 0, None
        if needs_rehash(u.password_hash):
            u.password_hash = hash_pw(password)
        result = {"token": make_token(u), "role": u.role, "full_name": u.full_name,
                  "must_change_password": u.must_change_password}
        s.commit()
        return result


def current_user(allow_pending_password_change: bool = False):
    """Зависимость FastAPI. Пока пароль не сменён (must_change_password), доступен только /me и смена пароля."""
    def dep(authorization: str = Header("")):
        try:
            uid = int(jwt.decode(authorization.removeprefix("Bearer "), SECRET, algorithms=["HS256"])["sub"])
        except Exception:
            raise HTTPException(401, "Нужен вход")
        with Session(engine) as s:
            u = s.get(User, uid)
            if not u or not u.is_active:
                raise HTTPException(401, "Учётная запись недоступна")
            if u.must_change_password and not allow_pending_password_change:
                raise HTTPException(403, "Необходимо сменить пароль")
            return {"id": u.id, "role": u.role, "name": u.full_name, "login": u.login}
    return dep


def need(action: str):
    base = current_user()

    def dep(authorization: str = Header("")):
        u = base(authorization)
        if action not in PERMS.get(u["role"], set()):
            raise HTTPException(403, "Недостаточно прав")
        return u
    return dep
