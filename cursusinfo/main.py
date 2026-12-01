"""Web application: Student UI, Back-office input UI, Integration reports and OOAPI endpoint.

Run:  uv run uvicorn cursusinfo.main:app --reload
"""

from __future__ import annotations

import logging
import math
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware

from . import spec
from .auth import (LoginRequired, LoginThrottle, User, UserDirectory, check_csrf, csrf_token, current_user,
                   require_admin, require_user)
from .config import APP_DIR, Settings
from .integration import (FIELD_BY_KEY, FIELDS, LANGUAGES, LEVELS, MODES, Catalogue, CombinedCourse, completeness,
                          enrolment_status, is_empty, missing_fields, normalize_form, validate)
from .ooapi import OOAPI, build_router, problem
from .ops import OsirisWatcher, RateLimiter, check_new_osiris
from .osiris import FACULTIES, KNOWN_BLOCKS, OsirisData, load_osiris_csv
from .store import Store
from .timeline import BLOCKS, academic_year, blocks_covered, course_timeline

log = logging.getLogger("cursusinfo")
PAGE_SIZE = 30
MAX_COMPARE = 4


@dataclass
class AppState:
    settings: Settings
    store: Store
    osiris: OsirisData
    catalogue: Catalogue
    api: OOAPI
    _search: dict[str, str] | None = None
    last_rejected: str | None = None
    _facets: dict | None = None
    _covered: dict[str, list[str]] | None = None
    _year: object = False

    @classmethod
    def load(cls, settings: Settings, store: Store | None = None) -> "AppState":
        osiris = load_osiris_csv(settings.osiris_csv)
        if osiris.fatal:
            log.error(osiris.fatal)
        return cls.build(settings, store or Store(settings.database), osiris)

    @classmethod
    def build(cls, settings: Settings, store: Store, osiris: OsirisData) -> "AppState":
        cat = Catalogue(osiris, store.all())
        return cls(settings, store, osiris, cat, OOAPI(cat, settings.base_url, settings.contact_email))

    def year(self):
        if self._year is False:
            self._year = academic_year(self.osiris)
        return self._year

    def covered(self, code: str) -> list[str]:
        """Blocks 1-4 in which a course has teaching (cached per Osiris load)."""
        if self._covered is None:
            y = self.year()
            self._covered = {c: blocks_covered(oc, y) for c, oc in self.osiris.courses.items()}
        return self._covered.get(code, [])

    def facets(self) -> dict:
        """Filter options; they depend only on the Osiris data, so compute them once."""
        if self._facets is None:
            courses = self.osiris.courses.values()
            present = {b for c in courses for b in c.blocks}
            self._facets = {
                "departments": sorted({(c.department_code, c.department_name, c.faculty) for c in courses},
                                      key=lambda x: x[1].lower()),
                "faculties": sorted({c.faculty for c in courses}),
                "blocks": [b for b in KNOWN_BLOCKS if b in present],
            }
        return self._facets

    def refresh_inputs(self) -> None:
        self.catalogue.inputs = self.store.all()
        self._search = None

    def search_text(self) -> dict[str, str]:
        if self._search is None:
            out = {}
            for c in self.catalogue.courses():
                o, d = c.osiris, c.data or {}
                out[c.code] = " ".join([o.code, o.short_name_nl, o.short_name_en, o.long_name_nl, o.long_name_en,
                                        o.department_name, d.get("name_en", ""), d.get("name_nl", ""),
                                        d.get("description_en", ""),
                                        " ".join(o.teachers) if self.settings.show_staff_ids else ""]).lower()
            self._search = out
        return self._search


def local_time(value: str | None) -> str:
    """Stored timestamps are UTC; show them in the server's local time."""
    if not value:
        return ""
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%-d %b %Y %H:%M")
    except ValueError:
        return value


def create_app(settings: Settings | None = None, store: Store | None = None) -> FastAPI:
    settings = settings or Settings()
    problems = settings.production_problems()
    if settings.production and problems:
        raise RuntimeError("Refusing to start in production with unsafe settings:\n- " + "\n- ".join(problems))
    for p in problems:
        log.warning("Not production-ready: %s", p)

    def apply_osiris(app_: FastAPI, new: OsirisData, actor: str | None = None, ip: str | None = None):
        """Swap in a new Osiris file only if it passes the safety checks."""
        with app_.state.lock:
            current = app_.state.s
            result = check_new_osiris(new, current.osiris, settings.osiris_min_ratio)
            if result.accepted:
                app_.state.s = AppState.build(settings, current.store, new)
            else:
                current.last_rejected = result.message
            current.store.audit("osiris_reload" if result.accepted else "osiris_reload_rejected", actor, ip, result.message)
        (log.info if result.accepted else log.error)(result.message)
        return result

    @asynccontextmanager
    async def lifespan(app_: FastAPI):
        watcher = None
        if settings.osiris_reload_seconds > 0:
            watcher = OsirisWatcher(settings.osiris_csv, settings.osiris_reload_seconds,
                                    lambda new: apply_osiris(app_, new, "osiris-watcher"))
            watcher.start()
        yield
        if watcher:
            watcher.stop()

    app = FastAPI(title="Cursusinfo", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.s = AppState.load(settings, store)
    app.state.lock = threading.Lock()
    api_limiter = RateLimiter(settings.rate_limit_api)
    login_limiter = RateLimiter(settings.rate_limit_login)

    def client_ip(request: Request) -> str:
        # Behind a reverse proxy, run uvicorn with --proxy-headers --forwarded-allow-ips=<proxy ip>
        # so this is the real client address and not the proxy's.
        return request.client.host if request.client else "unknown"

    def audit(request: Request, event: str, username: str | None = None, detail: str = "") -> None:
        st(request).store.audit(event, username, client_ip(request), detail)
        log.info("audit %s user=%s ip=%s %s", event, username, client_ip(request), detail)
    users = UserDirectory(settings.users_file)
    throttle = LoginThrottle()
    templates = Jinja2Templates(directory=str(APP_DIR / "templates"))
    t_env = templates.env
    t_env.globals.update(FIELDS=FIELDS, FIELD_BY_KEY=FIELD_BY_KEY, LEVELS=LEVELS, LANGUAGES=LANGUAGES, MODES=MODES,
                         FACULTIES=FACULTIES, KNOWN_BLOCKS=KNOWN_BLOCKS, is_empty=is_empty, enrolment_status=enrolment_status,
                         completeness_of=completeness, BLOCKS=BLOCKS,
                         settings=settings)
    t_env.filters["nicedate"] = lambda d: d.strftime("%-d %b %Y") if d else "–"
    t_env.filters["extract"] = lambda key, mapping: mapping.get(key, key)
    t_env.filters["isodate"] = local_time

    def st(request: Request) -> AppState:
        return request.app.state.s

    def render(request: Request, name: str, ctx: dict | None = None, status: int = 200) -> HTMLResponse:
        ctx = dict(ctx or {})
        ctx.update(request=request, user=current_user(request), csrf=csrf_token(request),
                   flash=request.session.pop("flash", None), covered=st(request).covered)
        return templates.TemplateResponse(request, name, ctx, status_code=status)

    def flash(request: Request, kind: str, text: str) -> None:
        request.session["flash"] = [kind, text]

    # ---------- middleware ----------
    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        path = request.url.path
        limiter = None
        if path.startswith("/ooapi/"):
            limiter = api_limiter
        elif path.startswith("/admin/login") or path.startswith("/admin/auth/"):
            limiter = login_limiter if request.method == "POST" or "/oidc" in path or "/auth/" in path else None
        if limiter is not None:
            allowed, retry = limiter.hit(client_ip(request))
            if not allowed:
                headers = {"Retry-After": str(retry)}
                if path.startswith("/ooapi/"):
                    r = problem(429, "Too many requests", f"Try again in {retry} seconds.")
                    r.headers.update(headers)
                    return r
                return PlainTextResponse(f"Too many attempts. Try again in {retry} seconds.", status_code=429, headers=headers)
        # Rights live in users.json, not in the cookie: re-check them on every request, so
        # removing someone or changing their departments takes effect immediately.
        sess_user = request.session.get("user") if not path.startswith("/static/") else None
        if sess_user:
            fresh = users.lookup(sess_user.get("username", ""), sess_user.get("auth_method", "local"))
            if fresh is None:
                request.session.clear()
                log.info("Signed out %s: no longer in users.json", sess_user.get("username"))
            elif fresh.to_session() != sess_user:
                request.session["user"] = fresh.to_session()
        response = await call_next(request)
        if settings.https_only_cookies:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        response.headers.setdefault("Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.url.path.startswith("/admin"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(GZipMiddleware, minimum_size=800)
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, session_cookie="cursusinfo_session",
                       same_site="lax", https_only=settings.https_only_cookies, max_age=8 * 3600)
    app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")
    app.include_router(build_router(lambda request: request.app.state.s.api))

    # ---------- errors ----------
    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, exc: LoginRequired):
        return RedirectResponse("/admin/login?" + urlencode({"next": request.url.path}), status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/ooapi/"):
            titles = {404: "Resource not found", 405: "Method not allowed"}
            return problem(exc.status_code, titles.get(exc.status_code, str(exc.detail)))
        titles = {400: "Something is wrong with the request", 403: "You don't have access to this page",
                  404: "Page not found", 405: "Not allowed"}
        return render(request, "error.html", {"title": titles.get(exc.status_code, "Error"), "detail": exc.detail,
                                              "status": exc.status_code}, exc.status_code)

    # ---------- OIDC (optional) ----------
    oauth = None
    if settings.oidc_enabled:
        from authlib.integrations.starlette_client import OAuth
        oauth = OAuth()
        oauth.register("idp", server_metadata_url=settings.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration",
                       client_id=settings.oidc_client_id, client_secret=settings.oidc_client_secret,
                       client_kwargs={"scope": "openid profile email", "code_challenge_method": "S256"})

    def safe_next(target: str | None) -> str:
        return target if target and target.startswith("/admin") and not target.startswith("//") else "/admin"

    def sign_in(request: Request, user: User) -> None:
        request.session.clear()  # new session on login, prevents session fixation
        request.session["user"] = user.to_session()

    # ======================= Student UI =======================
    def course_filters(request: Request) -> dict:
        q = request.query_params
        return {k: q.get(k, "").strip() for k in ("q", "faculty", "department", "block", "lang", "level", "info", "sort")}

    def apply_filters(s: AppState, f: dict) -> list[CombinedCourse]:
        courses = s.catalogue.courses()
        if f["q"]:
            terms = f["q"].lower().split()
            text = s.search_text()
            courses = [c for c in courses if all(t in text[c.code] for t in terms)]
        if f["faculty"]:
            courses = [c for c in courses if c.osiris.faculty == f["faculty"]]
        if f["department"]:
            courses = [c for c in courses if c.osiris.department_code == f["department"]]
        if f["block"]:
            courses = [c for c in courses if f["block"] in s.covered(c.code)]
        if f["lang"]:
            courses = [c for c in courses if (c.data or {}).get("teaching_language") == f["lang"]]
        if f["level"]:
            courses = [c for c in courses if (c.data or {}).get("level") == f["level"]]
        if f["info"] == "1":
            courses = [c for c in courses if c.has_info]
        if f["sort"] == "code":
            courses.sort(key=lambda c: c.code)
        elif f["sort"] == "start":
            courses.sort(key=lambda c: (min((o.start_date for o in c.osiris.offerings if o.start_date), default=date.max), c.name.lower()))
        else:
            courses.sort(key=lambda c: (not c.has_info, c.name.lower()))
        return courses

    @app.get("/", response_class=HTMLResponse)
    def course_list(request: Request):
        s = st(request)
        f = course_filters(request)
        results = apply_filters(s, f)
        try:
            page = max(1, int(request.query_params.get("page", 1)))
        except ValueError:
            page = 1
        pages = max(1, math.ceil(len(results) / PAGE_SIZE))
        page = min(page, pages)
        facets = s.facets()
        depts = facets["departments"]
        if f["faculty"]:
            depts = [d for d in depts if d[2] == f["faculty"]]
        ctx = {"courses": results[(page - 1) * PAGE_SIZE: page * PAGE_SIZE], "total": len(results), "page": page,
               "pages": pages, "f": f, "departments": depts, "blocks": facets["blocks"],
               "faculties": facets["faculties"],
               "with_info": sum(1 for code in s.catalogue.inputs if code in s.osiris.courses
                                and s.catalogue.inputs[code].published is not None),
               "all_count": len(s.osiris.courses),
               "page_url": lambda n: "/?" + urlencode({**{k: v for k, v in f.items() if v}, "page": n}),
               "osiris_ok": not s.osiris.fatal}
        partial = request.headers.get("X-Partial") == "1"
        response = render(request, "_results.html" if partial else "list.html", ctx)
        # The fragment and the full page share a URL; without Vary a browser can show the
        # bare fragment when going back to this page.
        response.headers["Vary"] = "X-Partial"
        if partial:
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/course/{code}", response_class=HTMLResponse)
    def course_detail(code: str, request: Request):
        c = st(request).catalogue.course(code)
        if c is None:
            raise HTTPException(404, f"There is no course with code {code} in the Osiris data.")
        user = current_user(request)
        return render(request, "course.html", {"c": c, "preview": False, "today": date.today(),
                                               "can_edit": bool(user and user.can_edit(c.osiris)),
                                               "timeline": course_timeline(c.osiris, st(request).year(), date.today())})

    @app.get("/compare", response_class=HTMLResponse)
    def compare(request: Request):
        s = st(request)
        codes = list(dict.fromkeys(x.strip() for x in request.query_params.getlist("c") if x.strip()))[:MAX_COMPARE]
        found = [s.catalogue.course(x) for x in codes]
        missing = [x for x, c in zip(codes, found) if c is None]
        courses = [c for c in found if c is not None]
        return render(request, "compare.html", {"courses": courses, "missing": missing, "max": MAX_COMPARE})

    @app.get("/about", response_class=HTMLResponse)
    def about(request: Request):
        s = st(request)
        return render(request, "about.html", {"published": len(s.api.published_courses()), "osiris": s.osiris})

    @app.get("/healthz")
    def healthz(request: Request):
        """For monitoring: 200 when healthy, 503 when the data cannot be served."""
        s = st(request)
        checks: dict = {"osiris": "ok", "database": "ok"}
        if s.osiris.fatal or not s.osiris.courses:
            checks["osiris"] = s.osiris.fatal or "no courses loaded"
        try:
            counts = s.store.counts()
        except Exception as e:  # noqa: BLE001
            checks["database"] = f"error: {type(e).__name__}"
            counts = {}
        healthy = all(v == "ok" for v in checks.values())
        body = {"status": "ok" if healthy else "degraded", "checks": checks, "courses": len(s.osiris.courses),
                "osirisLoadedAt": s.osiris.loaded_at.isoformat(timespec="seconds"), **counts}
        if getattr(s, "last_rejected", None):
            body["lastRejectedReload"] = s.last_rejected
        return JSONResponse(body, status_code=200 if healthy else 503, headers={"Cache-Control": "no-store"})

    # ======================= Back-office =======================
    @app.get("/admin/login", response_class=HTMLResponse)
    def login_form(request: Request, next: str = "/admin"):
        if current_user(request):
            return RedirectResponse(safe_next(next), status_code=303)
        return render(request, "admin/login.html", {"next": safe_next(next), "error": None,
                                                    "oidc": settings.oidc_enabled, "local": settings.enable_local_login})

    @app.post("/admin/login", response_class=HTMLResponse)
    async def login(request: Request):
        form = await request.form()
        check_csrf(request, form.get("csrf"))
        nxt = safe_next(form.get("next"))
        if not settings.enable_local_login:
            raise HTTPException(403, "The local test login is switched off. Use 'Sign in with your institution account'.")
        username = (form.get("username") or "").strip().lower()
        ctx = {"next": nxt, "oidc": settings.oidc_enabled, "local": True, "username": username}
        if throttle.blocked(username):
            audit(request, "login_throttled", username)
            return render(request, "admin/login.html", {**ctx, "error": "Too many failed attempts. Wait 5 minutes and try again."}, 429)
        user = users.check_password(username, form.get("password") or "")
        if user is None:
            throttle.fail(username)
            audit(request, "login_failed", username)
            return render(request, "admin/login.html", {**ctx, "error": "Username or password is incorrect."}, 401)
        throttle.reset(username)
        sign_in(request, user)
        audit(request, "login", username, "local")
        return RedirectResponse(nxt, status_code=303)

    @app.get("/admin/login/oidc")
    async def login_oidc(request: Request):
        if oauth is None:
            raise HTTPException(404, "OpenID Connect is not configured.")
        return await oauth.idp.authorize_redirect(request, settings.base_url.rstrip("/") + "/admin/auth/callback")

    @app.get("/admin/auth/callback")
    async def oidc_callback(request: Request):
        if oauth is None:
            raise HTTPException(404, "OpenID Connect is not configured.")
        try:
            token = await oauth.idp.authorize_access_token(request)
        except Exception as e:  # authlib raises several error types
            log.warning("OIDC login failed: %s", e)
            audit(request, "oidc_login_failed", None, type(e).__name__)
            raise HTTPException(400, "Signing in with the identity provider failed. Try again.")
        claims = token.get("userinfo") or {}
        username = str(claims.get(settings.oidc_username_claim) or "").lower()
        user = users.lookup(username, "oidc") if username else None
        if user is None:
            shown = username or str(claims.get("sub") or "an unknown account")
            audit(request, "oidc_login_refused", shown, "authenticated, but not in users.json")
            raise HTTPException(403, f"You signed in as '{shown}', but you have no rights to manage course "
                                     "information. Ask an administrator to add you.")
        sign_in(request, user)
        audit(request, "login", username, "oidc")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/logout")
    async def logout(request: Request):
        form = await request.form()
        check_csrf(request, form.get("csrf"))
        u = current_user(request)
        if u:
            audit(request, "logout", u.username)
        request.session.clear()
        return RedirectResponse("/", status_code=303)

    @app.get("/admin", response_class=HTMLResponse)
    def dashboard(request: Request):
        user = require_user(request)
        s = st(request)
        q = request.query_params.get("q", "").strip().lower()
        status = request.query_params.get("status", "")
        mine = [c for c in s.catalogue.courses() if user.can_edit(c.osiris)]
        counts = {"total": len(mine)}
        for c in mine:
            counts[c.status] = counts.get(c.status, 0) + 1
        rows = mine
        if q:
            text = s.search_text()
            rows = [c for c in rows if all(t in text[c.code] for t in q.split())]
        if status:
            rows = [c for c in rows if c.status == status]
        order = {"changes pending": 0, "draft": 1, "no input": 2, "published": 3}
        rows.sort(key=lambda c: (order.get(c.status, 9), c.name.lower()))
        try:
            page = max(1, int(request.query_params.get("page", 1)))
        except ValueError:
            page = 1
        pages = max(1, math.ceil(len(rows) / 50))
        page = min(page, pages)
        return render(request, "admin/dashboard.html", {
            "rows": rows[(page - 1) * 50: page * 50], "found": len(rows), "counts": counts, "q": q, "status": status,
            "page": page, "pages": pages, "osiris": s.osiris,
            "page_url": lambda n: "/admin?" + urlencode({"q": q, "status": status, "page": n})})

    def editable_course(request: Request, code: str) -> tuple[User, CombinedCourse]:
        user = require_user(request)
        c = st(request).catalogue.course(code, use_draft=True)
        if c is None:
            raise HTTPException(404, f"Course {code} does not exist in the Osiris data, so information cannot be added for it.")
        if not user.can_edit(c.osiris):
            audit(request, "access_denied", user.username, f"edit {code}")
            raise HTTPException(403, f"You can edit {user.scope_text()}. Course {code} belongs to department "
                                     f"{c.osiris.department_code} ({c.osiris.faculty}).")
        return user, c

    @app.get("/admin/course/{code}", response_class=HTMLResponse)
    def edit_form(code: str, request: Request):
        user, c = editable_course(request, code)
        data = dict(c.input.draft) if c.input else {}
        return render(request, "admin/edit.html", {"c": c, "data": data, "errors": {}, "missing": missing_fields(data),
                                                   "completeness": completeness(data)})

    @app.post("/admin/course/{code}", response_class=HTMLResponse)
    async def edit_submit(code: str, request: Request):
        user, c = editable_course(request, code)
        form = await request.form()
        check_csrf(request, form.get("csrf"))
        raw = {k: (form.getlist(k) if FIELD_BY_KEY.get(k) and FIELD_BY_KEY[k].kind == "multiselect" else form.get(k))
               for k in FIELD_BY_KEY}
        data = normalize_form(raw)
        action = form.get("action")
        publish = action == "submit"
        errors = validate(data, for_publish=publish)
        if errors:
            msg = ("Not published yet: fill in or fix the highlighted fields." if publish
                   else "Not saved: fix the highlighted fields.")
            return render(request, "admin/edit.html", {"c": c, "data": data, "errors": errors, "error_msg": msg,
                                                       "missing": missing_fields(data), "completeness": completeness(data)}, 422)
        with request.app.state.lock:
            s = st(request)  # inside the lock: a concurrent Osiris reload may have swapped the state
            if publish:
                s.store.submit(code, data, user.username)
                s.store.audit("publish", user.username, client_ip(request), code)
            else:
                s.store.save_draft(code, data, user.username)
            s.refresh_inputs()
        if publish:
            flash(request, "success", "Published. Students can now see this information, and it is available through the OOAPI endpoint.")
        else:
            left = missing_fields(data)
            flash(request, "info", "Draft saved. " + (f"Still missing: {', '.join(f.label for f in left)}." if left
                                                        else "Everything is filled in; you can publish when ready."))
        return RedirectResponse(f"/admin/course/{code}", status_code=303)

    @app.get("/admin/course/{code}/preview", response_class=HTMLResponse)
    def preview(code: str, request: Request):
        user, c = editable_course(request, code)
        return render(request, "course.html", {"c": c, "preview": True, "today": date.today(), "can_edit": True,
                                               "timeline": course_timeline(c.osiris, st(request).year(), date.today())})

    @app.get("/admin/course/{code}/history", response_class=HTMLResponse)
    def history(code: str, request: Request):
        user, c = editable_course(request, code)
        entries = st(request).store.history(code)
        diffs = []
        for i, e in enumerate(entries):
            prev = entries[i + 1].data if i + 1 < len(entries) else {}
            changes = []
            for f in FIELDS:
                a, b = prev.get(f.key), e.data.get(f.key)
                if (a or None) != (b or None):
                    changes.append((f, a, b))
            diffs.append((e, changes))
        return render(request, "admin/history.html", {"c": c, "diffs": diffs})

    @app.get("/admin/integration", response_class=HTMLResponse)
    def integration_report(request: Request):
        require_user(request)
        s = st(request)
        severity = request.query_params.get("severity", "")
        issues = [i for i in s.osiris.issues if not severity or i.severity == severity]
        return render(request, "admin/integration.html", {
            "osiris": s.osiris, "issues": issues[:500], "last_rejected": s.last_rejected, "issue_total": len(issues), "severity": severity,
            "unlinked": s.catalogue.unlinked_inputs, "published": len(s.api.published_courses()),
            "with_input": sum(1 for c in s.catalogue.courses() if c.input)})

    @app.post("/admin/reload")
    async def reload_osiris(request: Request):
        user = require_admin(request)
        form = await request.form()
        check_csrf(request, form.get("csrf"))
        result = apply_osiris(request.app, load_osiris_csv(settings.osiris_csv), user.username, client_ip(request))
        flash(request, "success" if result.accepted else "error", result.message)
        return RedirectResponse("/admin/integration", status_code=303)

    @app.get("/admin/audit", response_class=HTMLResponse)
    def audit_log(request: Request):
        require_admin(request)
        return render(request, "admin/audit.html", {"entries": st(request).store.audit_entries(300)})

    @app.get("/admin/ooapi-check", response_class=HTMLResponse)
    def ooapi_check(request: Request):
        require_admin(request)
        results = spec.self_check(st(request).api)
        by_route: dict[str, list] = {}
        for r in results:
            by_route.setdefault(r.route, []).append(r)
        return render(request, "admin/ooapi_check.html", {"results": results, "by_route": by_route,
                                                          "failed": [r for r in results if not r.ok]})

    @app.get("/admin/ooapi-check.json")
    def ooapi_check_json(request: Request):
        require_admin(request)
        results = spec.self_check(st(request).api)
        return JSONResponse({"checked": len(results), "failed": sum(not r.ok for r in results),
                             "results": [{"url": r.url, "route": r.route, "errors": r.errors} for r in results if not r.ok]})

    return app



_app: FastAPI | None = None


def __getattr__(name: str):
    """`cursusinfo.main:app` for uvicorn, created on first use, so importing this module
    (e.g. in tests) does not open the real database or read the real Osiris file."""
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(name)
