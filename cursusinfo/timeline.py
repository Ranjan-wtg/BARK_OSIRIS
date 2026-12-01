"""The academic year as UU students know it: four blocks.

Block date ranges are derived from the Osiris file itself (earliest start and latest
end of all offerings that start in that block), so nothing is hard-coded per year.
Used for the year strip on course cards and the timeline on course pages.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .osiris import OsirisCourse, OsirisData

BLOCKS = ("1", "2", "3", "4")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True)
class Year:
    blocks: dict[str, tuple[date, date]]  # block -> (start, end)

    @property
    def start(self) -> date:
        return min(s for s, _ in self.blocks.values())

    @property
    def end(self) -> date:
        return max(e for _, e in self.blocks.values())


def academic_year(osiris: OsirisData) -> Year | None:
    ranges: dict[str, tuple[date, date]] = {}
    for off in osiris.offerings.values():
        if off.block in BLOCKS and off.start_date and off.end_date:
            s, e = ranges.get(off.block, (off.start_date, off.end_date))
            ranges[off.block] = (min(s, off.start_date), max(e, off.end_date))
    if len(ranges) != 4:
        return None
    # A block runs until the next one starts (the latest course end can spill into the next block).
    for a, b in zip(BLOCKS, BLOCKS[1:]):
        s, e = ranges[a]
        ranges[a] = (s, min(e, ranges[b][0] - timedelta(days=1)))
    return Year({b: ranges[b] for b in BLOCKS})


def blocks_covered(course: OsirisCourse, year: Year | None) -> list[str]:
    """Blocks during which the course has teaching, judged by its dates (so 'JAAR',
    'SEM1' and odd codes like '1-GS' are placed correctly too)."""
    if year is None:
        return [b for b in BLOCKS if b in course.blocks]
    out = []
    for b, (bs, be) in year.blocks.items():
        for off in course.offerings:
            if off.start_date and off.end_date and off.start_date <= be and off.end_date >= bs:
                # ignore overlaps of a few days at the edges
                overlap = (min(off.end_date, be) - max(off.start_date, bs)).days
                if overlap >= 14:
                    out.append(b)
                    break
    return out


def course_timeline(course: OsirisCourse, year: Year | None, today: date, width: int = 1000) -> dict | None:
    """Geometry for an inline SVG: block bands, teaching bars, enrolment windows, month ticks
    and today's line, on a 0..width horizontal scale."""
    dated = [o for o in course.offerings if o.start_date and o.end_date]
    if year is None or not dated:
        return None
    lo = min([year.start] + [o.enroll_start for o in dated if o.enroll_start])
    hi = max([year.end] + [o.end_date for o in dated])
    lo = date(lo.year, lo.month, 1)
    span = (hi - lo).days or 1

    def x(d: date) -> float:
        return round(max(0, min(span, (d - lo).days)) / span * width, 1)

    months = []
    d = lo
    while d <= hi:
        months.append({"x": x(d), "label": MONTHS[d.month - 1], "year": d.year if d.month in (1, 9) or d == lo else None})
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    bands = [{"block": b, "x": x(s), "w": max(1, x(e) - x(s)), "label": f"Block {b}"} for b, (s, e) in year.blocks.items()]
    rows = []
    for o in dated:
        row = {"label": o.block_label, "x": x(o.start_date), "w": max(4, x(o.end_date) - x(o.start_date)),
               "start": o.start_date, "end": o.end_date, "enrol": None}
        if o.enroll_start and o.enroll_end:
            row["enrol"] = {"x": x(o.enroll_start), "w": max(4, x(o.enroll_end) - x(o.enroll_start)),
                            "start": o.enroll_start, "end": o.enroll_end}
        rows.append(row)
    return {"width": width, "months": months, "bands": bands, "rows": rows,
            "today": x(today) if lo <= today <= hi else None, "start": lo, "end": hi}
