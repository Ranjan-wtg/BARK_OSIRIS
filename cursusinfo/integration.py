"""The Integration: links Osiris data with back-office input (US5).

- Link key: the Osiris course code (CURSUS). The input UI only accepts codes that exist
  in the Osiris file, so every input links to exactly one course.
- Every combined field carries its source ("osiris" or "input"), so the Student UI and
  OOAPI endpoint can show where a value came from.
- Missing information is reported per field; input that no longer matches an Osiris
  course (e.g. after a new CSV is loaded) is reported as unlinked, not silently dropped.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .osiris import PLACEHOLDER_NAME, OsirisCourse, OsirisData
from .store import CourseInput

LEVELS = {"bachelor": "Bachelor", "master": "Master", "doctoral": "Doctoral (PhD)", "undefined": "Not level-specific"}
LANGUAGES = {"nld": "Dutch", "eng": "English"}
MODES = {"on campus": "On campus", "online": "Online", "hybrid": "Hybrid",
         "distance-learning": "Distance learning", "situated": "On location"}


@dataclass(frozen=True)
class FieldDef:
    key: str
    label: str
    kind: str  # text, textarea, lines, select, multiselect, number
    required: bool  # needed before the information can be published
    ooapi: str
    help: str = ""
    options: dict | None = None
    recommended: bool = False  # counts towards completeness, not needed to publish


FIELDS: list[FieldDef] = [
    FieldDef("description_en", "Course description (English)", "textarea", True, "description",
             "What the course is about, in a few paragraphs. At least 40 characters."),
    FieldDef("description_nl", "Course description (Dutch)", "textarea", False, "description",
             "Optional Dutch version of the description.", recommended=False),
    FieldDef("learning_outcomes", "Learning outcomes", "lines", True, "learningOutcomes",
             "One learning outcome per line. Start with what students can do, e.g. 'Analyse …'."),
    FieldDef("assessment", "Assessment", "textarea", True, "assessment",
             "How students are assessed, e.g. 'Written exam (60%) and group paper (40%)'."),
    FieldDef("resources", "Reading list and materials", "lines", False, "resources",
             "One item per line (book, article or link).", recommended=True),
    FieldDef("study_load_ects", "Study load (EC)", "number", True, "studyLoad",
             "Number of European Credits, e.g. 7.5."),
    FieldDef("level", "Level", "select", True, "level", "", LEVELS),
    FieldDef("teaching_language", "Main teaching language", "select", True, "teachingLanguage", "", LANGUAGES),
    FieldDef("mode_of_delivery", "Mode of delivery", "multiselect", False, "modeOfDelivery", "", MODES, recommended=True),
    FieldDef("name_en", "Course name (English)", "text", False, "name",
             "Leave empty to use the Osiris name."),
    FieldDef("name_nl", "Course name (Dutch)", "text", False, "name",
             "Leave empty to use the Osiris name."),
]
FIELD_BY_KEY = {f.key: f for f in FIELDS}
COMPLETENESS_FIELDS = [f for f in FIELDS if f.required or f.recommended]


def _clean_lines(value: str) -> list[str]:
    return [line.strip().lstrip("-•*").strip() for line in (value or "").splitlines() if line.strip().lstrip("-•*").strip()]


def normalize_form(form: dict) -> dict:
    """Turn submitted form values into the stored data shape. Does not validate."""
    data: dict = {}
    for f in FIELDS:
        if f.kind == "multiselect":
            raw = form.get(f.key) or []
            if isinstance(raw, str):
                raw = [raw]
            data[f.key] = [v for v in raw if v]
        elif f.kind == "lines":
            data[f.key] = _clean_lines(form.get(f.key, ""))
        elif f.kind == "text":
            data[f.key] = " ".join((form.get(f.key) or "").split())  # names: one line, single spaces
        else:
            data[f.key] = (form.get(f.key) or "").strip()
    return data


def is_empty(value) -> bool:
    return value in (None, "", [], {})


def validate(data: dict, for_publish: bool) -> dict[str, str]:
    """Return {field_key: message}. Format errors always count; missing required fields
    only block publishing, so coordinators can save half-finished drafts."""
    errors: dict[str, str] = {}
    for f in FIELDS:
        v = data.get(f.key)
        if is_empty(v):
            if for_publish and f.required:
                errors[f.key] = f"{f.label} is required before publishing."
            continue
        if f.kind in ("text", "textarea") and PLACEHOLDER_NAME.match(v.strip()):
            errors[f.key] = f"'{v.strip()}' is a placeholder, not real information. Leave the field empty until you have it."
            continue
        if f.kind == "lines":
            junk = [line for line in v if PLACEHOLDER_NAME.match(line)]
            if junk:
                errors[f.key] = f"Remove placeholder lines such as '{junk[0]}'. Leave the field empty until you have the information."
                continue
        if f.kind == "number":
            try:
                n = float(str(v).replace(",", "."))
            except ValueError:
                errors[f.key] = "Enter a number, e.g. 7.5."
                continue
            if n != n or not (0 < n <= 60):  # n != n catches NaN
                errors[f.key] = "Study load must be more than 0 and at most 60 EC."
            elif (n * 2) != int(n * 2):
                errors[f.key] = "Use whole or half credits, e.g. 5 or 7.5."
        elif f.kind == "select" and v not in (f.options or {}):
            errors[f.key] = "Choose one of the options."
        elif f.kind == "multiselect" and any(x not in (f.options or {}) for x in v):
            errors[f.key] = "Unknown option selected."
        elif f.key == "description_en" and len(v) < 40:
            errors[f.key] = "Write at least 40 characters, so students get a real idea of the course."
        elif f.kind in ("text",) and len(v) > 256:
            errors[f.key] = "Keep this under 256 characters."
        elif f.kind == "textarea" and len(v) > 10000:
            errors[f.key] = "Keep this under 10,000 characters."
        elif f.kind == "lines" and len(v) > 50:
            errors[f.key] = "Use at most 50 lines."
    if "study_load_ects" not in errors and not is_empty(data.get("study_load_ects")):
        # Store one canonical form: "7,5", "7.50" and "7.5" all become "7.5"; "1e1" becomes "10".
        data["study_load_ects"] = f"{float(str(data['study_load_ects']).replace(',', '.')):g}"
    return errors


def missing_fields(data: dict | None) -> list[FieldDef]:
    data = data or {}
    return [f for f in COMPLETENESS_FIELDS if is_empty(data.get(f.key))]


def completeness(data: dict | None) -> int:
    filled = len(COMPLETENESS_FIELDS) - len(missing_fields(data))
    return round(100 * filled / len(COMPLETENESS_FIELDS))


def ects(data: dict | None) -> float | None:
    try:
        return float((data or {}).get("study_load_ects", ""))
    except (TypeError, ValueError):
        return None


@dataclass
class Sourced:
    value: object
    source: str | None  # "osiris", "input" or None when missing


@dataclass
class CombinedCourse:
    osiris: OsirisCourse
    input: CourseInput | None
    use_draft: bool = False  # back-office preview shows the draft; students see published

    @property
    def code(self) -> str:
        return self.osiris.code

    @property
    def data(self) -> dict | None:
        if self.input is None:
            return None
        return self.input.draft if self.use_draft else self.input.published

    @property
    def status(self) -> str:
        return self.input.status if self.input else "no input"

    def get(self, key: str) -> Sourced:
        d = self.data or {}
        if key == "name_en":
            return Sourced(d["name_en"], "input") if d.get("name_en") else Sourced(self.osiris.display_name, "osiris")
        if key == "name_nl":
            return Sourced(d["name_nl"], "input") if d.get("name_nl") else Sourced(self.osiris.long_name_nl or self.osiris.short_name_nl, "osiris")
        v = d.get(key)
        return Sourced(v, "input") if not is_empty(v) else Sourced(None, None)

    @property
    def name(self) -> str:
        return str(self.get("name_en").value)

    @property
    def has_info(self) -> bool:
        return self.data is not None

    @property
    def completeness(self) -> int:
        return completeness(self.data)

    @property
    def missing(self) -> list[FieldDef]:
        return missing_fields(self.data)

    @property
    def ects(self) -> float | None:
        return ects(self.data)

    @property
    def publishable(self) -> bool:
        """True when all fields OOAPI requires are present in the published version."""
        return self.input is not None and self.input.published is not None and not validate(dict(self.input.published), True)


def enrolment_status(offering, today: date | None = None) -> tuple[str, str]:
    """(state, text) for an offering's enrolment window: open, upcoming, closed or unknown."""
    today = today or date.today()
    s, e = offering.enroll_start, offering.enroll_end
    if not s or not e:
        return "unknown", "Enrolment dates not available"
    if today < s:
        return "upcoming", f"Enrolment opens {s:%-d %b %Y}"
    if today <= e:
        return "open", f"Enrolment open until {e:%-d %b %Y}"
    return "closed", f"Enrolment closed on {e:%-d %b %Y}"


class Catalogue:
    """The combined view the Student UI and OOAPI endpoint read from.

    The combined course list is built once and cached; it is rebuilt only when the
    back-office input changes (assigning `inputs`) or a new Osiris file is loaded
    (which creates a new Catalogue)."""

    def __init__(self, osiris: OsirisData, inputs: dict[str, CourseInput] | None = None):
        self.osiris = osiris
        self._inputs: dict[str, CourseInput] = inputs or {}
        self._courses: list[CombinedCourse] | None = None
        self._published: list[CombinedCourse] | None = None

    @property
    def inputs(self) -> dict[str, CourseInput]:
        return self._inputs

    @inputs.setter
    def inputs(self, value: dict[str, CourseInput]) -> None:
        # Invalidate; the next reader rebuilds. Readers hold their own reference to the old list.
        self._inputs = value
        self._courses = None
        self._published = None

    def course(self, code: str, use_draft: bool = False) -> CombinedCourse | None:
        oc = self.osiris.courses.get(code)
        if oc is None:
            return None
        return CombinedCourse(oc, self._inputs.get(code), use_draft)

    def courses(self) -> list[CombinedCourse]:
        """A new list each call (callers may sort or filter it); the items are shared."""
        cached = self._courses
        if cached is None:
            cached = [CombinedCourse(oc, self._inputs.get(code)) for code, oc in self.osiris.courses.items()]
            self._courses = cached
        return list(cached)

    def published(self) -> list[CombinedCourse]:
        cached = self._published
        if cached is None:
            cached = [c for c in self.courses() if c.publishable]
            self._published = cached
        return list(cached)

    @property
    def unlinked_inputs(self) -> list[CourseInput]:
        return [i for code, i in self.inputs.items() if code not in self.osiris.courses]
