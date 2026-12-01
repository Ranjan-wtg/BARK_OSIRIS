"""Write a cleaned copy of the Osiris CSV, using the same rules the app applies on import.

  uv run python scripts/clean_osiris_csv.py                       # default input -> "<name> (cleaned).csv"
  uv run python scripts/clean_osiris_csv.py in.csv out.csv

The original file is never changed. The cleaned copy:
- drops blank rows and test courses (e.g. "Dummy; Nep Cursus"),
- empties placeholder names ("0", "Hahahaha ??") so another language's name is used,
- repairs names ("brain ? how" -> "brain – how", "4Rechten" -> "Rechten", extra spaces),
- keeps one row per offering per teacher, the same columns, ';' separator, UTF-8.
A summary of every change is printed; the app's Integration report shows the same list.
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cursusinfo.config import Settings  # noqa: E402
from cursusinfo.osiris import REQUIRED_COLUMNS, load_osiris_csv  # noqa: E402


def fmt(d) -> str:
    return f"{d.day}-{d.month}-{d.year}" if d else ""


def main() -> None:
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else Settings().osiris_csv
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.with_name(f"{src.stem} (cleaned){src.suffix}")
    if dst.resolve() == src.resolve():
        sys.exit("Refusing to overwrite the original file; choose another output name.")
    data = load_osiris_csv(src)
    if data.fatal:
        sys.exit(data.fatal)
    rows = 0
    with dst.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, delimiter=";", lineterminator="\r\n")
        w.writerow(REQUIRED_COLUMNS)
        for c in data.courses.values():
            for o in c.offerings:
                for t in o.teachers or [""]:
                    w.writerow([o.offering_id, c.faculty, c.department_code, c.department_name, c.code,
                                c.short_name_nl, c.short_name_en, c.long_name_nl, c.long_name_en, o.year, o.block,
                                fmt(o.start_date), fmt(o.end_date), t, fmt(o.enroll_start), fmt(o.enroll_end)])
                    rows += 1
    print(f"Read {src.name}: {data.total_lines} lines, {data.blank_lines} blank, {data.rows_rejected} rejected.")
    for code, reason in data.excluded_courses.items():
        print(f"  left out {code}: {reason}")
    for i in data.fixes:
        print(f"  corrected {i.course_code}: {i.message}")
    print(f"Wrote {dst.name}: {rows} rows, {len(data.courses)} courses, {len(data.offerings)} offerings (UTF-8).")
    if data.warnings:
        print(f"{len(data.warnings)} warnings were kept as-is (e.g. non-standard start blocks); see the Integration report.")


if __name__ == "__main__":
    main()
