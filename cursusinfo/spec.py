"""Validate OOAPI responses against the official OOAPI v5.0 specification (US6).

The spec files in spec/ooapi-v5 are an unmodified copy of the v5.0 release of
https://github.com/open-education-api/specification (licence in that folder).
Schemas are resolved through their relative $refs, exactly as published.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml
from openapi_schema_validator import OAS30ReadValidator
from openapi_schema_validator import oas30_format_checker
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT4

SPEC_DIR = Path(__file__).resolve().parent / "spec" / "ooapi-v5"

# Which spec definition each of our routes must satisfy.
# /offerings/{id} is a oneOf over Course/Component/ProgramOffering in the spec. A course
# offering is also a valid ProgramOffering (both only require startDate/endDate), so a
# strict oneOf can never pass for any course offering. We validate it against
# CourseOffering, which is what the spec intends for offeringType "course".
ROUTE_SCHEMAS = {
    "/": "paths/Service.yaml#/get/responses/200/content/application~1json/schema",
    "/courses": "paths/CourseCollection.yaml#/get/responses/200/content/application~1json/schema",
    "/courses/{courseId}": "paths/CourseInstance.yaml#/get/responses/200/content/application~1json/schema",
    "/courses/{courseId}/offerings": "paths/CourseOfferingCollection.yaml#/get/responses/200/content/application~1json/schema",
    "/offerings/{offeringId}": "schemas/CourseOffering.yaml",
    "/organizations": "paths/OrganizationCollection.yaml#/get/responses/200/content/application~1json/schema",
    "/organizations/{organizationId}": "paths/OrganizationInstance.yaml#/get/responses/200/content/application~1json/schema",
    "/organizations/{organizationId}/courses": "paths/OrganizationCourseCollection.yaml#/get/responses/200/content/application~1json/schema",
    "/academic-sessions": "paths/AcademicSessionCollection.yaml#/get/responses/200/content/application~1json/schema",
    "/academic-sessions/{academicSessionId}": "paths/AcademicSessionInstance.yaml#/get/responses/200/content/application~1json/schema",
    "problem": "schemas/Problem.yaml",
}


@lru_cache(maxsize=1)
def registry() -> Registry:
    resources = []
    for p in SPEC_DIR.rglob("*.yaml"):
        contents = yaml.safe_load(p.read_text(encoding="utf-8"))
        resources.append((p.resolve().as_uri(), Resource.from_contents(contents, default_specification=DRAFT4)))
    return Registry().with_resources(resources)


@lru_cache(maxsize=None)
def validator_for(route: str) -> OAS30ReadValidator:
    target = ROUTE_SCHEMAS[route]
    file_part, _, pointer = target.partition("#")
    uri = (SPEC_DIR / file_part).resolve().as_uri() + (f"#{pointer}" if pointer else "")
    return OAS30ReadValidator({"$ref": uri}, registry=registry(), format_checker=oas30_format_checker)


def validate(route: str, instance: dict) -> list[str]:
    errors = sorted(validator_for(route).iter_errors(instance), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(map(str, e.absolute_path)) or '(root)'}: {e.message[:300]}" for e in errors]


@dataclass
class CheckResult:
    route: str
    url: str
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def self_check(api, max_items: int | None = None) -> list[CheckResult]:
    """Build every response the endpoint can produce and validate each one against
    the spec. `api` is an ooapi.OOAPI instance."""
    results: list[CheckResult] = []

    def check(route: str, url: str, payload: dict) -> None:
        results.append(CheckResult(route, url, validate(route, payload)))

    base = "/ooapi/v5"
    check("/", f"{base}/", api.service_obj())
    courses = api.published_courses()[:max_items] if max_items else api.published_courses()
    pages = api.get_courses({"pageSize": "250"})
    for n in range(1, pages["totalPages"] + 1):
        check("/courses", f"{base}/courses?pageSize=250&pageNumber={n}", api.get_courses({"pageSize": "250", "pageNumber": str(n)}))
    from .ooapi import uid
    for c in courses:
        cid = uid("course", c.code)
        check("/courses/{courseId}", f"{base}/courses/{cid}", api.get_course(cid))
        check("/courses/{courseId}/offerings", f"{base}/courses/{cid}/offerings", api.get_course_offerings(cid, {"pageSize": "250"}))
        for off in api.offerings_of(c):
            oid = uid("offering", off.offering_id)
            check("/offerings/{offeringId}", f"{base}/offerings/{oid}", api.get_offering(oid))
    check("/organizations", f"{base}/organizations?pageSize=250", api.get_organizations({"pageSize": "250"}))
    for oid in list(api.orgs)[:max_items] if max_items else api.orgs:
        check("/organizations/{organizationId}", f"{base}/organizations/{oid}", api.get_organization(oid))
        check("/organizations/{organizationId}/courses", f"{base}/organizations/{oid}/courses",
              api.get_organization_courses(oid, {"pageSize": "250"}))
    check("/academic-sessions", f"{base}/academic-sessions?pageSize=250", api.get_sessions({"pageSize": "250"}))
    for sid in api.sessions:
        check("/academic-sessions/{academicSessionId}", f"{base}/academic-sessions/{sid}", api.get_session(sid))
    return results
