"""Mật khẩu, đăng nhập và phân quyền."""
import hashlib
import hmac
import logging
import os
import secrets
import time
from collections import defaultdict, deque

from fastapi import Depends, HTTPException, Request

from .db import Database

ROLES = ("viewer", "editor", "admin")
logger = logging.getLogger("uvicorn.error")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${_scrypt(password, salt).hex()}"


def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024 * 1024)


def verify_password(password: str, stored: str) -> bool:
    salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt)), bytes.fromhex(digest))


_DUMMY = hash_password("x")  # để tài khoản không tồn tại cũng tốn thời gian như nhau


def ensure_admin(db: Database) -> None:
    with db.connect() as con:
        if con.execute("SELECT 1 FROM users").fetchone():
            return
        password = os.environ.get("ADMIN_PASSWORD") or secrets.token_urlsafe(12)
        con.execute("INSERT INTO users (username, password_hash, role) VALUES ('admin',?,'admin')",
                    (hash_password(password),))
    if not os.environ.get("ADMIN_PASSWORD"):
        logger.warning("Đã tạo tài khoản quản trị: admin / %s", password)


class LoginLimiter:
    """Tối đa 10 lần sai trong 5 phút cho mỗi tài khoản và mỗi địa chỉ."""

    def __init__(self, limit: int = 10, window: int = 300):
        self.limit, self.window = limit, window
        self.failures: dict[str, deque] = defaultdict(deque)

    def blocked(self, *keys: str) -> bool:
        now = time.monotonic()
        for key in keys:
            q = self.failures[key]
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return True
        return False

    def fail(self, *keys: str) -> None:
        for key in keys:
            self.failures[key].append(time.monotonic())


def authenticate(db: Database, username: str, password: str):
    with db.connect() as con:
        user = con.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    ok = verify_password(password, user["password_hash"] if user else _DUMMY)
    return user if user and ok else None


def current_user(request: Request) -> dict:
    """Đọc lại DB mỗi lần, nên đổi quyền, đổi mật khẩu hay xoá tài khoản có hiệu lực ngay."""
    with request.app.state.db.connect() as con:
        user = con.execute("SELECT * FROM users WHERE id=?", (request.session.get("uid"),)).fetchone()
    if not user or request.session.get("pw") != user["password_hash"][:16]:
        raise HTTPException(401, "Bạn cần đăng nhập.")
    return {"id": user["id"], "username": user["username"], "role": user["role"]}


def require(role: str):
    def check(user: dict = Depends(current_user)) -> dict:
        if ROLES.index(user["role"]) < ROLES.index(role):
            raise HTTPException(403, "Bạn không có quyền làm việc này.")
        return user
    return check
