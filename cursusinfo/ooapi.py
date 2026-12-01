"""OOAPI v5 endpoint (US6), mounted at /ooapi/v5.

Implements the read-only subset needed for course information:
  GET /                                   service metadata
  GET /courses, /courses/{courseId}       courses
  GET /courses/{courseId}/offerings       course offerings (from Osiris)
  GET /offerings/{offeringId}             one offering
  GET /organizations, /organizations/{id}, /organizations/{id}/courses
  GET /academic-sessions, /academic-sessions/{id}

Design decisions (documented for the jury):
- OOAPI requires UUIDs. IDs are UUIDv5 values derived from Osiris codes, so they are
  stable across restarts and re-imports, without storing a mapping table.
- OOAPI requires a course description, level and teaching language. These only exist
  after a coordinator publishes them, so /courses lists *published* courses only.
  Unpublished courses are visible in the Student UI (with Osiris data) but not here.
- /persons is not offered: the Osiris file contains staff account IDs only, not the
  names and e-mail addresses a Person object requires. Coordinators are returned as
  identifiers.
- The data is public course information, so the endpoint is read-only and needs no
  login (same as the Student UI). Only GET is allowed.
"""

from __future__ import annotations

import math
import uuid
from datetime import date
from typing import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .integration import Catalogue, CombinedCourse
from .osiris import FACULTIES, KNOWN_BLOCKS, Offering

NAMESPACE = uuid.UUID("6f1c3a52-8d1e-5b9a-9c33-0d7f6c2b1a10")
PAGE_SIZES = (10, 20, 50, 100, 250)
SPEC_URL = "https://github.com/open-education-api/specification/tree/v5.0/v5"


def uid(kind: str, key: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{kind}:{key}"))


def lts(value: str, lang: str = "en-GB") -> dict:
    return {"language": lang, "value": value}


class OOAPIError(Exception):
    def __init__(self, status: int, title: str, detail: str = ""):
        self.status, self.title, self.detail = status, title, detail


def problem(status: int, title: str, detail: str = "") -> JSONResponse:
    body = {"status": str(status), "title": title}
    if detail:
        body["detail"] = detail
    return JSONResponse(body, status_code=status, media_type="application/problem+json")


class OOAPI:
    """Builds OOAPI objects from the catalogue. Kept separate from the HTTP layer so the
    same functions feed both the endpoint and the self-validation report."""

    def __init__(self, catalogue: Catalogue, base_url: str, contact_email: str):
        self.cat = catalogue
        self.base_url = base_url.rstrip("/")
        self.contact_email = contact_email
        self._index()

    # ---------- indexes (UUID -> source key) ----------
    def _index(self) -> None:
        o = self.cat.osiris
        self.course_ids = {uid("course", c): c for c in o.courses}
        self.offering_ids = {uid("offering", k): k for k in o.offerings}
        self.orgs: dict[str, dict] = {}
        root = uid("org", "root")
        self.root_org = root
        self.orgs[root] = {"type": "root", "code": "UU", "name_nl": "Universiteit Utrecht", "name_en": "Utrecht University", "parent": None}
        for c in o.courses.values():
            fid = uid("org", f"faculty:{c.faculty}")
            if fid not in self.orgs:
                nl, en = FACULTIES.get(c.faculty, (c.faculty, c.faculty))
                self.orgs[fid] = {"type": "faculty", "code": c.faculty, "name_nl": f"Faculteit {nl}", "name_en": f"Faculty of {en}", "parent": root}
            did = uid("org", f"department:{c.department_code}")
            if did not in self.orgs:
                self.orgs[did] = {"type": "department", "code": c.department_code, "name_nl": c.department_name,
                                  "name_en": c.department_name, "parent": fid}
        # Academic sessions, derived from the offering dates in the Osiris file.
        self.sessions: dict[str, dict] = {}
        by_key: dict[tuple[str, str], list[Offering]] = {}
        for off in o.offerings.values():
            if off.start_date and off.end_date:
                by_key.setdefault((off.year, off.block), []).append(off)
        years: dict[str, list[Offering]] = {}
        for (year, block), offs in by_key.items():
            years.setdefault(year, []).extend(offs)
        for year, offs in years.items():
            yid = uid("session", year)
            nxt = str(int(year) + 1) if year.isdigit() else ""
            self.sessions[yid] = {"code": year, "type": "academic year", "name": f"Academic year {year}-{nxt}".rstrip("-"),
                                  "start": min(x.start_date for x in offs), "end": max(x.end_date for x in offs), "parent": None}
        for (year, block), offs in by_key.items():
            sid = uid("session", f"{year}:{block}")
            stype = "semester" if block.startswith("SEM") else ("academic year" if block == "JAAR" else "period")
            label = KNOWN_BLOCKS.get(block, f"Start block {block}")
            self.sessions[sid] = {"code": f"{year}-{block}", "type": stype, "name": f"{label} {year}",
                                  "start": min(x.start_date for x in offs), "end": max(x.end_date for x in offs),
                                  "parent": uid("session", year)}

    # ---------- object builders ----------
    def published_courses(self) -> list[CombinedCourse]:
        return self.cat.published()

    def course_obj(self, c: CombinedCourse) -> dict:
        d = c.data or {}
        name = [lts(str(c.get("name_en").value))]
        nl = c.get("name_nl").value
        if nl:
            name.append(lts(str(nl), "nl-NL"))
        desc = [lts(d["description_en"])]
        if d.get("description_nl"):
            desc.append(lts(d["description_nl"], "nl-NL"))
        obj = {
            "courseId": uid("course", c.code),
            "primaryCode": {"codeType": "identifier", "code": c.code},
            "name": name,
            "abbreviation": c.code,
            "studyLoad": {"studyLoadUnit": "ects", "value": float(d["study_load_ects"])},
            "description": desc,
            "teachingLanguage": d["teaching_language"],
            "learningOutcomes": [[lts(x)] for x in d.get("learning_outcomes", [])],
            "level": d["level"],
            "assessment": [lts(d["assessment"])],
            "coordinators": [uid("person", t) for t in c.osiris.teachers],
            "organization": uid("org", f"department:{c.osiris.department_code}"),
            "link": f"{self.base_url}/course/{c.code}",
            "ext": {
                "sources": {
                    "osiris": ["abbreviation", "organization", "coordinators", "offerings"]
                    + (["name"] if c.get("name_en").source == "osiris" else []),
                    "backOffice": [k for k in ("description", "learningOutcomes", "assessment", "resources", "studyLoad",
                                               "level", "teachingLanguage", "modeOfDelivery")]
                    + (["name"] if c.get("name_en").source == "input" else []),
                },
                "publishedAt": c.input.published_at if c.input else None,
            },
        }
        if d.get("mode_of_delivery"):
            obj["modeOfDelivery"] = list(d["mode_of_delivery"])
        if d.get("resources"):
            obj["resources"] = list(d["resources"])
        return obj

    def offering_obj(self, off: Offering, c: CombinedCourse) -> dict:
        d = c.data or {}
        obj = {
            "offeringId": uid("offering", off.offering_id),
            "primaryCode": {"codeType": "offeringCode", "code": off.offering_id},
            "offeringType": "course",
            "academicSession": uid("session", f"{off.year}:{off.block}"),
            "name": [lts(f"{c.name} ({off.block_label} {off.year})")],
            "abbreviation": c.code,
            "description": [lts(d["description_en"])],
            "teachingLanguage": d["teaching_language"],
            "resultExpected": True,
            "startDate": off.start_date.isoformat(),
            "endDate": off.end_date.isoformat(),
            "course": uid("course", c.code),
            "organization": uid("org", f"department:{c.osiris.department_code}"),
            "ext": {"source": "osiris", "startBlock": off.block},
        }
        if d.get("mode_of_delivery"):
            obj["modeOfDelivery"] = list(d["mode_of_delivery"])
        if off.enroll_start:
            obj["enrollStartDate"] = off.enroll_start.isoformat()
        if off.enroll_end:
            obj["enrollEndDate"] = off.enroll_end.isoformat()
        return obj

    def offerings_of(self, c: CombinedCourse) -> list[Offering]:
        # OOAPI needs start and end dates; offerings without valid dates are left out
        # (they are listed in the Integration report).
        return [o for o in c.osiris.offerings if o.start_date and o.end_date]

    def org_obj(self, oid: str) -> dict:
        o = self.orgs[oid]
        obj = {
            "organizationId": oid,
            "primaryCode": {"codeType": "organizationId", "code": o["code"]},
            "organizationType": o["type"],
            "name": [lts(o["name_en"]), lts(o["name_nl"], "nl-NL")],
            "shortName": o["code"],
            "children": [k for k, v in self.orgs.items() if v["parent"] == oid],
        }
        if o["parent"]:
            obj["parent"] = o["parent"]
        return obj

    def session_obj(self, sid: str) -> dict:
        s = self.sessions[sid]
        obj = {
            "academicSessionId": sid,
            "academicSessionType": s["type"],
            "primaryCode": {"codeType": "identifier", "code": s["code"]},
            "name": [lts(s["name"])],
            "startDate": s["start"].isoformat(),
            "endDate": s["end"].isoformat(),
        }
        if s["parent"]:
            obj["parent"] = s["parent"]
            obj["year"] = s["parent"]
        else:
            obj["children"] = [k for k, v in self.sessions.items() if v["parent"] == sid]
        return obj

    def service_obj(self) -> dict:
        return {
            "contactEmail": self.contact_email,
            "specification": SPEC_URL,
            "documentation": f"{self.base_url}/about#ooapi",
            "ext": {"implementation": "cursusinfo (UU Osiris Hackathon)", "ooapiVersion": "5.0",
                    "scope": "read-only; published course information"},
        }

    # ---------- collection helpers ----------
    @staticmethod
    def paginate(items: list, page_size: int, page_number: int) -> dict:
        total_pages = max(1, math.ceil(len(items) / page_size))
        start = (page_number - 1) * page_size
        return {
            "pageSize": page_size,
            "pageNumber": page_number,
            "hasPreviousPage": page_number > 1,
            "hasNextPage": page_number < total_pages,
            "totalPages": total_pages,
            "items": items[start:start + page_size],
        }

    @staticmethod
    def paging_params(q) -> tuple[int, int]:
        try:
            size = int(q.get("pageSize", 10))
            number = int(q.get("pageNumber", 1))
        except ValueError:
            raise OOAPIError(400, "Bad request", "pageSize and pageNumber must be integers.")
        if size not in PAGE_SIZES:
            raise OOAPIError(400, "Bad request", f"pageSize must be one of {', '.join(map(str, PAGE_SIZES))}.")
        if number < 1:
            raise OOAPIError(400, "Bad request", "pageNumber must be 1 or higher.")
        return size, number

    @staticmethod
    def sort_param(q, allowed: dict[str, Callable], default: str) -> list[tuple[Callable, bool]]:
        keys = [k for k in (q.get("sort") or default).split(",") if k]
        out = []
        for k in keys:
            if k.lstrip("-") not in allowed:
                raise OOAPIError(400, "Bad request", f"Cannot sort on '{k}'. Allowed: {', '.join(allowed)}.")
            out.append((allowed[k.lstrip("-")], k.startswith("-")))
        return out

    @staticmethod
    def apply_sort(items: list[dict], sorts) -> list[dict]:
        for key, reverse in reversed(sorts):
            items = sorted(items, key=key, reverse=reverse)
        return items

    # ---------- endpoint logic (shared by HTTP routes and the self-check) ----------
    def get_courses(self, q: dict, courses: list[CombinedCourse] | None = None) -> dict:
        size, number = self.paging_params(q)
        objs = [self.course_obj(c) for c in (courses if courses is not None else self.published_courses())]
        if q.get("primaryCode"):
            objs = [o for o in objs if o["primaryCode"]["code"] == q["primaryCode"]]
        if q.get("q"):
            term = q["q"].lower()
            objs = [o for o in objs if term in o["abbreviation"].lower()
                    or any(term in n["value"].lower() for n in o["name"] + o["description"])]
        if q.get("teachingLanguage"):
            objs = [o for o in objs if o["teachingLanguage"] == q["teachingLanguage"]]
        if q.get("level"):
            objs = [o for o in objs if o["level"] == q["level"]]
        if q.get("modeOfDelivery"):
            objs = [o for o in objs if q["modeOfDelivery"] in o.get("modeOfDelivery", [])]
        sorts = self.sort_param(q, {"name": lambda o: o["name"][0]["value"].lower(), "courseId": lambda o: o["courseId"]}, "name")
        return self.paginate(self.apply_sort(objs, sorts), size, number)

    def _course_or_404(self, course_id: str) -> CombinedCourse:
        code = self.course_ids.get(course_id)
        c = self.cat.course(code) if code else None
        if c is None or not c.publishable:
            raise OOAPIError(404, "Resource not found", f"No published course with courseId {course_id}.")
        return c

    def get_course(self, course_id: str) -> dict:
        return self.course_obj(self._course_or_404(course_id))

    def get_course_offerings(self, course_id: str, q: dict) -> dict:
        c = self._course_or_404(course_id)
        size, number = self.paging_params(q)
        objs = [self.offering_obj(o, c) for o in self.offerings_of(c)]
        for param in ("since", "until"):
            if q.get(param):
                try:
                    q[param] = date.fromisoformat(q[param]).isoformat()
                except ValueError:
                    raise OOAPIError(400, "Bad request", f"{param} must be a date like 2026-09-01.") from None
        if q.get("since"):
            objs = [o for o in objs if o["startDate"] >= q["since"]]
        if q.get("until"):
            objs = [o for o in objs if o["endDate"] <= q["until"]]
        sorts = self.sort_param(q, {"startDate": lambda o: o["startDate"], "endDate": lambda o: o["endDate"],
                                    "name": lambda o: o["name"][0]["value"], "offeringId": lambda o: o["offeringId"]}, "startDate")
        return self.paginate(self.apply_sort(objs, sorts), size, number)

    def get_offering(self, offering_id: str) -> dict:
        key = self.offering_ids.get(offering_id)
        off = self.cat.osiris.offerings.get(key) if key else None
        c = self.cat.course(off.course_code) if off else None
        if off is None or c is None or not c.publishable or not (off.start_date and off.end_date):
            raise OOAPIError(404, "Resource not found", f"No published offering with offeringId {offering_id}.")
        return self.offering_obj(off, c)

    def get_organizations(self, q: dict) -> dict:
        size, number = self.paging_params(q)
        objs = [self.org_obj(k) for k in self.orgs]
        if q.get("organizationType"):
            objs = [o for o in objs if o["organizationType"] == q["organizationType"]]
        if q.get("primaryCode"):
            objs = [o for o in objs if o["primaryCode"]["code"] == q["primaryCode"]]
        if q.get("q"):
            term = q["q"].lower()
            objs = [o for o in objs if any(term in n["value"].lower() for n in o["name"]) or term in o["shortName"].lower()]
        sorts = self.sort_param(q, {"name": lambda o: o["name"][0]["value"].lower(), "organizationId": lambda o: o["organizationId"]}, "name")
        return self.paginate(self.apply_sort(objs, sorts), size, number)

    def get_organization(self, org_id: str) -> dict:
        if org_id not in self.orgs:
            raise OOAPIError(404, "Resource not found", f"No organization with organizationId {org_id}.")
        return self.org_obj(org_id)

    def get_organization_courses(self, org_id: str, q: dict) -> dict:
        if org_id not in self.orgs:
            raise OOAPIError(404, "Resource not found", f"No organization with organizationId {org_id}.")
        o = self.orgs[org_id]

        def belongs(c: CombinedCourse) -> bool:
            if o["type"] == "root":
                return True
            if o["type"] == "faculty":
                return c.osiris.faculty == o["code"]
            return c.osiris.department_code == o["code"]

        return self.get_courses(q, [c for c in self.published_courses() if belongs(c)])

    def get_sessions(self, q: dict) -> dict:
        size, number = self.paging_params(q)
        objs = [self.session_obj(k) for k in self.sessions]
        if q.get("academicSessionType"):
            objs = [o for o in objs if o["academicSessionType"] == q["academicSessionType"]]
        if q.get("primaryCode"):
            objs = [o for o in objs if o["primaryCode"]["code"] == q["primaryCode"]]
        sorts = self.sort_param(q, {"startDate": lambda o: o["startDate"], "endDate": lambda o: o["endDate"],
                                    "name": lambda o: o["name"][0]["value"], "academicSessionId": lambda o: o["academicSessionId"]}, "startDate")
        return self.paginate(self.apply_sort(objs, sorts), size, number)

    def get_session(self, sid: str) -> dict:
        if sid not in self.sessions:
            raise OOAPIError(404, "Resource not found", f"No academic session with academicSessionId {sid}.")
        return self.session_obj(sid)


def build_router(get_api: Callable[[Request], OOAPI]) -> APIRouter:
    r = APIRouter(prefix="/ooapi/v5", tags=["OOAPI v5"])

    def run(fn: Callable[[], dict]) -> JSONResponse:
        try:
            return JSONResponse(fn(), headers={"Cache-Control": "public, max-age=60"})
        except OOAPIError as e:
            return problem(e.status, e.title, e.detail)

    @r.get("/")
    def service(request: Request):
        return run(lambda: get_api(request).service_obj())

    @r.get("/courses")
    def courses(request: Request):
        return run(lambda: get_api(request).get_courses(dict(request.query_params)))

    @r.get("/courses/{course_id}")
    def course(course_id: str, request: Request):
        return run(lambda: get_api(request).get_course(course_id))

    @r.get("/courses/{course_id}/offerings")
    def course_offerings(course_id: str, request: Request):
        return run(lambda: get_api(request).get_course_offerings(course_id, dict(request.query_params)))

    @r.get("/offerings/{offering_id}")
    def offering(offering_id: str, request: Request):
        return run(lambda: get_api(request).get_offering(offering_id))

    @r.get("/organizations")
    def organizations(request: Request):
        return run(lambda: get_api(request).get_organizations(dict(request.query_params)))

    @r.get("/organizations/{org_id}")
    def organization(org_id: str, request: Request):
        return run(lambda: get_api(request).get_organization(org_id))

    @r.get("/organizations/{org_id}/courses")
    def organization_courses(org_id: str, request: Request):
        return run(lambda: get_api(request).get_organization_courses(org_id, dict(request.query_params)))

    @r.get("/academic-sessions")
    def sessions(request: Request):
        return run(lambda: get_api(request).get_sessions(dict(request.query_params)))

    @r.get("/academic-sessions/{session_id}")
    def session(session_id: str, request: Request):
        return run(lambda: get_api(request).get_session(session_id))

    return r


def today() -> date:
    return date.today()
