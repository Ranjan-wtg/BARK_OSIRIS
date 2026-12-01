"""Read the Osiris course CSV export (US4).

The export has one row per *offering x teacher*. This module:
- decodes the file (UTF-8 if valid, otherwise Windows-1252, which is what Osiris produced),
- skips fully blank rows (and counts them),
- groups rows by CBLO_ID (the offering) and by CURSUS (the course),
- records every row it cannot read, or can only partly read, as an ImportIssue
  with the CSV line number, so the Integration can report it clearly.

Osiris data stays identifiable: every value read here is tagged with source "osiris"
further down the pipeline.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

REQUIRED_COLUMNS = [
    "CBLO_ID", "FACULTEIT", "DEPARTEMENT - CODE", "DEPARTEMENT - OMSCHRIJVING", "CURSUS",
    "Korte naam NL", "Korte naam EN", "Lange naam", "Lange naam EN", "COLLEGEJAAR",
    "AANVANGSBLOK", "STARTDATUM", "EINDDATUM", "DOCENT", "INSCHRIJVEN OPEN VANAF", "INSCHRIJVEN OPEN TM",
]

# UU faculty codes used in the export. Names are the official faculty names.
FACULTIES = {
    "BETA": ("Bètawetenschappen", "Science"),
    "DGK": ("Diergeneeskunde", "Veterinary Medicine"),
    "GEO": ("Geowetenschappen", "Geosciences"),
    "GNK": ("Geneeskunde", "Medicine"),
    "GW": ("Geesteswetenschappen", "Humanities"),
    "REBO": ("Recht, Economie, Bestuur en Organisatie", "Law, Economics and Governance"),
    "SW": ("Sociale Wetenschappen", "Social and Behavioural Sciences"),
}

# Start-block codes we can interpret. Anything else is kept as-is and flagged.
KNOWN_BLOCKS = {
    "1": "Block 1", "2": "Block 2", "3": "Block 3", "4": "Block 4",
    "JAAR": "Full year", "SEM1": "Semester 1", "SEM2": "Semester 2",
}

DATE_RE = re.compile(r"^\s*(\d{1,2})-(\d{1,2})-(\d{4})\s*$")

# Values Osiris uses when a name was never filled in ("0" for a missing English name),
# and obvious junk such as "Hahahaha ??". Treated as missing, so another name is shown.
PLACEHOLDER_NAME = re.compile(r"^(0+|-+|\.+|\?+|x+|n\.?v\.?t\.?|tbd|tba|onbekend|unknown|(ha){2,}h?a?\s*\?*)$", re.I)
# Test courses that are not real education and must not be shown to students.
TEST_COURSE = re.compile(r"^dummy\b|\bnep\s*cursus\b|\btestcode\b", re.I)
# A "?" between two words is a dash the export could not encode ("brain ? how genes").
LOST_DASH = re.compile(r"(?<=\w) \? (?=\w)")
LEADING_DIGITS = re.compile(r"^\d+(?=[A-ZÀ-Ý])")
NAME_FIELDS = {"short_name_nl": ("Korte naam NL", "short Dutch name"), "short_name_en": ("Korte naam EN", "short English name"),
               "long_name_nl": ("Lange naam", "Dutch name"), "long_name_en": ("Lange naam EN", "English name")}


def clean_names(raw: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Clean the four course names. Returns cleaned values and a list of notes describing
    every change, for the Integration report."""
    out, notes = {}, []
    for key, value in raw.items():
        label = NAME_FIELDS[key][1]
        v = " ".join(value.split())  # trim and collapse repeated spaces
        if PLACEHOLDER_NAME.match(v):
            notes.append(f"The {label} is '{v}', which is a placeholder, not a name; it is treated as missing.")
            v = ""
        elif LOST_DASH.search(v):
            notes.append(f"The {label} has '?' where a dash was lost in the export; shown with a dash.")
            v = LOST_DASH.sub(" – ", v)
        out[key] = v
    # "4Rechten in Utrecht 2024" next to the short name "Rechten in Utrecht 2024": a stray digit.
    for long_key, short_key in (("long_name_nl", "short_name_nl"), ("long_name_en", "short_name_en")):
        m = LEADING_DIGITS.match(out[long_key])
        if m and out[long_key][m.end():] == out[short_key]:
            notes.append(f"The {NAME_FIELDS[long_key][1]} '{out[long_key]}' starts with a stray '{m.group()}'; it is removed.")
            out[long_key] = out[long_key][m.end():]
    if not any(out.values()):
        notes.append("The course has no usable name in any language; its code is shown instead.")
    return out, notes


@dataclass
class ImportIssue:
    line: int | None
    severity: str  # "error" = row not used, "warning" = row used but something is off, "fixed" = corrected on import
    message: str
    course_code: str | None = None
    offering_id: str | None = None


@dataclass
class Offering:
    offering_id: str  # CBLO_ID
    course_code: str
    year: str
    block: str
    start_date: date | None
    end_date: date | None
    enroll_start: date | None
    enroll_end: date | None
    teachers: list[str] = field(default_factory=list)
    lines: list[int] = field(default_factory=list)

    @property
    def block_label(self) -> str:
        return KNOWN_BLOCKS.get(self.block, self.block)

    @property
    def block_is_standard(self) -> bool:
        return self.block in KNOWN_BLOCKS


@dataclass
class OsirisCourse:
    code: str
    faculty: str
    department_code: str
    department_name: str
    short_name_nl: str
    short_name_en: str
    long_name_nl: str
    long_name_en: str
    offerings: list[Offering] = field(default_factory=list)

    @property
    def teachers(self) -> list[str]:
        seen: dict[str, None] = {}
        for o in self.offerings:
            for t in o.teachers:
                seen.setdefault(t, None)
        return list(seen)

    @property
    def faculty_name_en(self) -> str:
        return FACULTIES.get(self.faculty, (self.faculty, self.faculty))[1]

    @property
    def blocks(self) -> list[str]:
        return sorted({o.block for o in self.offerings})

    @property
    def display_name(self) -> str:
        return self.long_name_en or self.short_name_en or self.long_name_nl or self.short_name_nl or self.code


@dataclass
class OsirisData:
    source: str
    loaded_at: datetime
    encoding: str
    total_lines: int = 0
    blank_lines: int = 0
    rows_used: int = 0
    rows_rejected: int = 0
    courses: dict[str, OsirisCourse] = field(default_factory=dict)
    offerings: dict[str, Offering] = field(default_factory=dict)
    issues: list[ImportIssue] = field(default_factory=list)
    fatal: str | None = None  # set when the file could not be read at all
    excluded_courses: dict[str, str] = field(default_factory=dict)  # code -> reason (e.g. test courses)

    @property
    def warnings(self) -> list[ImportIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    @property
    def errors(self) -> list[ImportIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def fixes(self) -> list[ImportIssue]:
        return [i for i in self.issues if i.severity == "fixed"]


def parse_date(value: str) -> date | None:
    m = DATE_RE.match(value or "")
    if not m:
        return None
    d, mth, y = (int(x) for x in m.groups())
    try:
        return date(y, mth, d)
    except ValueError:
        return None


def _decode(raw: bytes) -> tuple[str, str]:
    try:
        return raw.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), "cp1252"


def load_osiris_csv(path: Path | str) -> OsirisData:
    path = Path(path)
    data = OsirisData(source=str(path), loaded_at=datetime.now(), encoding="?")
    try:
        raw = path.read_bytes()
    except OSError as e:
        data.fatal = f"Cannot read the Osiris file {path.name}: {e.strerror or e}"
        return data
    text, data.encoding = _decode(raw)
    return parse_osiris_text(text, data)


def parse_osiris_text(text: str, data: OsirisData) -> OsirisData:
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=";")
    try:
        header = [h.strip() for h in next(reader)]
    except StopIteration:
        data.fatal = "The Osiris file is empty."
        return data
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        data.fatal = "The Osiris file is missing columns: " + ", ".join(missing)
        return data
    idx = {name: header.index(name) for name in REQUIRED_COLUMNS}

    for line_no, row in enumerate(reader, start=2):
        data.total_lines += 1
        if not any(cell.strip() for cell in row):
            data.blank_lines += 1
            continue
        if len(row) < len(header):
            row = row + [""] * (len(header) - len(row))
        get = lambda col: row[idx[col]].strip()  # noqa: E731

        code, oid = get("CURSUS"), get("CBLO_ID")
        if not code or not oid:
            data.rows_rejected += 1
            data.issues.append(ImportIssue(line_no, "error",
                "Row has no course code (CURSUS) or offering id (CBLO_ID), so it cannot be linked to a course.",
                code or None, oid or None))
            continue

        if code in data.excluded_courses:
            data.rows_rejected += 1
            continue
        names_raw = {key: get(col) for key, (col, _) in NAME_FIELDS.items()}
        test_name = next((v for v in names_raw.values() if TEST_COURSE.search(v)), None)
        if test_name:
            data.excluded_courses[code] = f"Test course ('{test_name}'): not real education, left out."
            data.rows_rejected += 1
            data.issues.append(ImportIssue(line_no, "error", data.excluded_courses[code], code, oid))
            continue

        dates = {}
        for col in ("STARTDATUM", "EINDDATUM", "INSCHRIJVEN OPEN VANAF", "INSCHRIJVEN OPEN TM"):
            raw_value = get(col)
            dates[col] = parse_date(raw_value)
            if raw_value and dates[col] is None:
                data.issues.append(ImportIssue(line_no, "warning",
                    f"{col} '{raw_value}' is not a valid date (expected d-m-yyyy); it is left empty.", code, oid))
            elif not raw_value:
                data.issues.append(ImportIssue(line_no, "warning", f"{col} is empty.", code, oid))
        s, e = dates["STARTDATUM"], dates["EINDDATUM"]
        if s and e and e < s:
            data.issues.append(ImportIssue(line_no, "warning", "End date is before start date.", code, oid))

        block = get("AANVANGSBLOK")
        teacher = get("DOCENT")

        existing = data.offerings.get(oid)
        if existing is not None and existing.course_code != code:
            data.rows_rejected += 1
            data.issues.append(ImportIssue(line_no, "error",
                f"Offering {oid} is linked to course {existing.course_code} on an earlier line, but to {code} here. Row skipped.",
                code, oid))
            continue

        course = data.courses.get(code)
        if course is None:
            names, notes = clean_names(names_raw)
            course = OsirisCourse(
                code=code, faculty=get("FACULTEIT"), department_code=get("DEPARTEMENT - CODE"),
                department_name=" ".join(get("DEPARTEMENT - OMSCHRIJVING").split()), **names,
            )
            data.courses[code] = course
            for note in notes:
                data.issues.append(ImportIssue(line_no, "fixed", note, code, oid))
            if course.faculty and course.faculty not in FACULTIES:
                data.issues.append(ImportIssue(line_no, "warning", f"Unknown faculty code '{course.faculty}'.", code, oid))

        offering = data.offerings.get(oid)
        if offering is None:
            offering = Offering(oid, code, get("COLLEGEJAAR"), block, s, e,
                                dates["INSCHRIJVEN OPEN VANAF"], dates["INSCHRIJVEN OPEN TM"])
            data.offerings[oid] = offering
            course.offerings.append(offering)
            if block and block not in KNOWN_BLOCKS:
                data.issues.append(ImportIssue(line_no, "warning",
                    f"Non-standard start block '{block}': shown as-is, not mapped to a block.", code, oid))
            elif not block:
                data.issues.append(ImportIssue(line_no, "warning", "Start block (AANVANGSBLOK) is empty.", code, oid))
            ee = dates["INSCHRIJVEN OPEN TM"]
            es = dates["INSCHRIJVEN OPEN VANAF"]
            if ee and es and ee < es:
                data.issues.append(ImportIssue(line_no, "warning", "Enrolment closes before it opens.", code, oid))
            if ee and e and ee > e:
                data.issues.append(ImportIssue(line_no, "warning",
                    f"Enrolment stays open until {ee:%-d %b %Y}, after the course ends on {e:%-d %b %Y}.", code, oid))
        elif (offering.start_date, offering.end_date, offering.block) != (s, e, block):
            data.issues.append(ImportIssue(line_no, "warning",
                f"Offering {oid} has different dates or block than on line {offering.lines[0]}; the first values are used.",
                code, oid))

        if teacher:
            if teacher not in offering.teachers:
                offering.teachers.append(teacher)
        else:
            data.issues.append(ImportIssue(line_no, "warning", "No teacher (DOCENT) on this row.", code, oid))
        offering.lines.append(line_no)
        data.rows_used += 1

    for course in data.courses.values():
        course.offerings.sort(key=lambda o: (o.start_date or date.max, o.offering_id))
    return data
