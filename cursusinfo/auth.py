"""Authentication and access rights for the back-office (US3).

Authentication (who are you?) and authorisation (what may you do?) are separate:

- Authentication: either the local *test* login (username + scrypt-hashed password
  from data/users.json), or OpenID Connect against an identity provider (e.g. the UU
  IdP or a self-hosted Keycloak) when OIDC_* settings are present.
- Authorisation: always local, from data/users.json. A user has a role:
    admin        may edit every course and see the Integration and OOAPI reports
    coordinator  may edit courses of the listed departments and/or faculties
  An OIDC user who is not listed in users.json is authenticated but gets no rights.

Passwords are never stored in plain text and no secrets are in the source code.
users.json is created with scripts/manage_users.py and is not committed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import HTTPException, Request

log = logging.getLogger("cursusinfo")

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        calc = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return hmac.compare_digest(calc.hex(), digest)
    except (ValueError, TypeError):
        return False


# Used to spend the same time on unknown usernames as on wrong passwords.
_DUMMY_HASH = hash_password(secrets.token_hex(8))


@dataclass
class User:
    username: str
    name: str
    role: str  # admin | coordinator
    departments: list[str] = field(default_factory=list)
    faculties: list[str] = field(default_factory=list)
    auth_method: str = "local"

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def can_edit(self, course) -> bool:
        """course is an osiris.OsirisCourse"""
        if self.is_admin:
            return True
        return self.role == "coordinator" and (
            course.department_code in self.departments or course.faculty in self.faculties
        )

    def scope_text(self) -> str:
        if self.is_admin:
            return "all courses"
        parts = []
        if self.faculties:
            parts.append("faculties " + ", ".join(self.faculties))
        if self.departments:
            parts.append("departments " + ", ".join(self.departments))
        return " and ".join(parts) or "no courses"

    def to_session(self) -> dict:
        return {"username": self.username, "name": self.name, "role": self.role, "departments": self.departments,
                "faculties": self.faculties, "auth_method": self.auth_method}

    @classmethod
    def from_session(cls, d: dict) -> "User":
        return cls(d["username"], d.get("name", d["username"]), d["role"], list(d.get("departments", [])),
                   list(d.get("faculties", [])), d.get("auth_method", "local"))


class UserDirectory:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._cache: tuple[tuple[int, int], dict] | None = None
        self.broken = False

    def _load(self) -> dict:
        """Read users.json, cached until the file changes. A corrupted file is logged and
        treated as empty, so nobody can sign in (fail closed) and nothing crashes."""
        try:
            st = self.path.stat()
        except OSError:
            return {}
        stamp = (st.st_mtime_ns, st.st_size)
        if self._cache is not None and self._cache[0] == stamp:
            return self._cache[1]
        try:
            users = json.loads(self.path.read_text(encoding="utf-8")).get("users", {})
            if not isinstance(users, dict):
                raise ValueError("'users' is not an object")
        except (ValueError, OSError) as e:
            log.error("Cannot read %s (%s): nobody can sign in until it is fixed.", self.path, e)
            self.broken = True
            return {}
        self.broken = False
        self._cache = (stamp, users)
        return users

    def lookup(self, username: str, auth_method: str) -> User | None:
        entry = self._load().get(username)
        if not entry or entry.get("role") not in ("admin", "coordinator"):
            return None
        return User(username, entry.get("name", username), entry["role"], entry.get("departments", []),
                    entry.get("faculties", []), auth_method)

    def check_password(self, username: str, password: str) -> User | None:
        entry = self._load().get(username)
        stored = (entry or {}).get("password") or _DUMMY_HASH
        ok = verify_password(password, stored)
        if not entry or not entry.get("password") or not ok:
            return None
        return self.lookup(username, "local")

    def save_user(self, username: str, *, role: str, name: str = "", password: str | None = None,
                  departments=(), faculties=()) -> None:
        current = self._load()
        if self.broken:
            raise RuntimeError(f"{self.path} is corrupted; fix or restore it from a backup before changing users.")
        data = {"users": dict(current)}
        entry = {"name": name or username, "role": role, "departments": list(departments), "faculties": list(faculties)}
        if password:
            entry["password"] = hash_password(password)
        data["users"][username] = entry
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        self.path.chmod(0o600)


class LoginThrottle:
    """At most `limit` failed logins per username per `window` seconds."""

    def __init__(self, limit: int = 5, window: int = 300):
        self.limit, self.window = limit, window
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def blocked(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            fails = [t for t in self._fails.get(key, []) if now - t < self.window]
            self._fails[key] = fails
            return len(fails) >= self.limit

    def fail(self, key: str) -> None:
        with self._lock:
            self._fails.setdefault(key, []).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


# ---------- request helpers ----------

def current_user(request: Request) -> User | None:
    d = request.session.get("user")
    return User.from_session(d) if d else None


class LoginRequired(Exception):
    pass


def require_user(request: Request) -> User:
    user = current_user(request)
    if user is None:
        raise LoginRequired()
    return user


def require_admin(request: Request) -> User:
    user = require_user(request)
    if not user.is_admin:
        raise HTTPException(403, "Only administrators can open this page.")
    return user


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = secrets.token_urlsafe(32)
        request.session["csrf"] = tok
    return tok


def check_csrf(request: Request, submitted: str | None) -> None:
    expected = request.session.get("csrf")
    if not expected or not submitted or not hmac.compare_digest(expected, submitted):
        raise HTTPException(400, "The form expired or was sent from another site. Reload the page and try again.")
