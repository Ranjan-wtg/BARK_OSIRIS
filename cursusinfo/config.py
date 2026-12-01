"""Settings, read from environment variables (see .env.example).

No secrets live in the source code. If SECRET_KEY is not set, a random key is
generated at start-up, which is fine for a demo but logs everyone out on restart.
"""

from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("cursusinfo")

APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent
DEFAULT_CSV = PROJECT_DIR.parent / "Osiris Course data CSV.csv"


@dataclass
class Settings:
    osiris_csv: Path = field(default_factory=lambda: Path(os.environ.get("OSIRIS_CSV", DEFAULT_CSV)))
    database: Path = field(default_factory=lambda: Path(os.environ.get("DATABASE", PROJECT_DIR / "data" / "cursusinfo.sqlite3")))
    users_file: Path = field(default_factory=lambda: Path(os.environ.get("USERS_FILE", PROJECT_DIR / "data" / "users.json")))
    secret_key: str = field(default_factory=lambda: os.environ.get("SECRET_KEY", ""))
    https_only_cookies: bool = field(default_factory=lambda: os.environ.get("HTTPS_ONLY_COOKIES", "0") == "1")
    base_url: str = field(default_factory=lambda: os.environ.get("BASE_URL", "http://localhost:8000"))
    contact_email: str = field(default_factory=lambda: os.environ.get("CONTACT_EMAIL", "cursusinfo@example.org"))
    # OpenID Connect (optional). When OIDC_ISSUER is set, "Sign in with UU" appears.
    oidc_issuer: str = field(default_factory=lambda: os.environ.get("OIDC_ISSUER", ""))
    oidc_client_id: str = field(default_factory=lambda: os.environ.get("OIDC_CLIENT_ID", ""))
    oidc_client_secret: str = field(default_factory=lambda: os.environ.get("OIDC_CLIENT_SECRET", ""))
    oidc_username_claim: str = field(default_factory=lambda: os.environ.get("OIDC_USERNAME_CLAIM", "preferred_username"))
    # Local test login (username + password from users.json). Turn off when OIDC is live.
    enable_local_login: bool = field(default_factory=lambda: os.environ.get("ENABLE_LOCAL_LOGIN", "1") == "1")
    # "development" (default) or "production". Production refuses unsafe settings at start-up.
    app_env: str = field(default_factory=lambda: os.environ.get("APP_ENV", "development").lower())
    # Show Osiris staff account IDs on public pages. Off by default: they are internal identifiers.
    show_staff_ids: bool = field(default_factory=lambda: os.environ.get("SHOW_STAFF_IDS", "0") == "1")
    # Requests per minute per client IP. 0 switches a limit off.
    rate_limit_api: int = field(default_factory=lambda: int(os.environ.get("RATE_LIMIT_API", "120")))
    rate_limit_login: int = field(default_factory=lambda: int(os.environ.get("RATE_LIMIT_LOGIN", "20")))
    # Check every N seconds whether the Osiris file changed, and reload it. 0 = off.
    osiris_reload_seconds: int = field(default_factory=lambda: int(os.environ.get("OSIRIS_RELOAD_SECONDS", "0")))
    # Refuse a new Osiris file that has fewer than this share of the current courses (protects
    # against a truncated export wiping the catalogue).
    osiris_min_ratio: float = field(default_factory=lambda: float(os.environ.get("OSIRIS_MIN_RATIO", "0.5")))
    backup_dir: Path = field(default_factory=lambda: Path(os.environ.get("BACKUP_DIR", PROJECT_DIR / "data" / "backups")))
    backup_keep: int = field(default_factory=lambda: int(os.environ.get("BACKUP_KEEP", "14")))

    def __post_init__(self) -> None:
        self._generated_secret = not self.secret_key
        if not self.secret_key:
            log.warning("SECRET_KEY not set: using a random key; sessions reset on restart.")
            self.secret_key = secrets.token_urlsafe(48)

    @property
    def production(self) -> bool:
        return self.app_env == "production"

    def production_problems(self) -> list[str]:
        """Settings that are acceptable for a demo but not for real users."""
        problems = []
        if self._generated_secret or len(self.secret_key) < 32:
            problems.append("SECRET_KEY must be set to a random value of at least 32 characters.")
        if not self.https_only_cookies:
            problems.append("HTTPS_ONLY_COOKIES must be 1 (run behind HTTPS).")
        if not self.base_url.startswith("https://"):
            problems.append("BASE_URL must start with https://.")
        if self.enable_local_login:
            problems.append("ENABLE_LOCAL_LOGIN must be 0; staff sign in through the identity provider.")
        if not self.oidc_enabled:
            problems.append("OIDC_ISSUER, OIDC_CLIENT_ID and OIDC_CLIENT_SECRET must be set.")
        elif not self.oidc_issuer.startswith("https://"):
            problems.append("OIDC_ISSUER must start with https://.")
        if self.contact_email.endswith("@example.org"):
            problems.append("CONTACT_EMAIL must be a real support address (it is published in the OOAPI service metadata).")
        return problems

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_client_id and self.oidc_client_secret)
