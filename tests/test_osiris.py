from cursusinfo.osiris import OsirisData, load_osiris_csv, parse_osiris_text, parse_date
from datetime import date, datetime

from conftest import CSV

HEADER = ("CBLO_ID;FACULTEIT;DEPARTEMENT - CODE;DEPARTEMENT - OMSCHRIJVING;CURSUS;Korte naam NL;Korte naam EN;"
          "Lange naam;Lange naam EN;COLLEGEJAAR;AANVANGSBLOK;STARTDATUM;EINDDATUM;DOCENT;INSCHRIJVEN OPEN VANAF;INSCHRIJVEN OPEN TM\n")


def parse(body: str) -> OsirisData:
    return parse_osiris_text(HEADER + body, OsirisData("test", datetime.now(), "utf-8"))


def test_real_file_counts():
    d = load_osiris_csv(CSV)
    assert d.fatal is None
    assert d.encoding == "cp1252"
    assert d.blank_lines == 6302
    assert d.rows_used == 4797
    assert d.rows_rejected == 3  # the two dummy test courses
    assert len(d.offerings) == 1996
    assert len(d.courses) == 1880
    # accented names decoded correctly
    assert any("é" in c.long_name_nl or "ë" in c.long_name_nl for c in d.courses.values())


def test_rows_grouped_and_teachers_collected():
    d = parse("1;SW;SOCB;Sociologie;C1;a;a;A;A;2026;1;7-9-2026;13-11-2026;t1;8-6-2026;26-6-2026\n"
              "1;SW;SOCB;Sociologie;C1;a;a;A;A;2026;1;7-9-2026;13-11-2026;t2;8-6-2026;26-6-2026\n"
              ";;;;;;;;;;;;;;;\n"
              "2;SW;SOCB;Sociologie;C1;a;a;A;A;2026;3;8-2-2027;23-4-2027;t1;2-11-2026;20-11-2026\n")
    assert d.blank_lines == 1
    assert list(d.courses) == ["C1"]
    c = d.courses["C1"]
    assert [o.offering_id for o in c.offerings] == ["1", "2"]
    assert c.offerings[0].teachers == ["t1", "t2"]
    assert c.teachers == ["t1", "t2"]


def test_unreadable_rows_are_reported_not_dropped_silently():
    d = parse(";SW;SOCB;Sociologie;;a;a;A;A;2026;1;7-9-2026;13-11-2026;t1;8-6-2026;26-6-2026\n"
              "5;SW;SOCB;Sociologie;C2;a;a;A;A;2026;X9;31-2-2026;13-11-2026;t1;8-6-2026;26-6-2026\n")
    assert d.rows_rejected == 1
    assert d.errors[0].line == 2
    msgs = " ".join(i.message for i in d.warnings)
    assert "Non-standard start block 'X9'" in msgs
    assert "STARTDATUM '31-2-2026' is not a valid date" in msgs
    assert d.offerings["5"].start_date is None


def test_conflicting_offering_is_rejected():
    d = parse("1;SW;SOCB;S;C1;a;a;A;A;2026;1;7-9-2026;13-11-2026;t1;8-6-2026;26-6-2026\n"
              "1;SW;SOCB;S;C9;a;a;A;A;2026;1;7-9-2026;13-11-2026;t1;8-6-2026;26-6-2026\n")
    assert d.rows_rejected == 1 and "C9" not in d.courses


def test_missing_columns_is_fatal():
    d = parse_osiris_text("A;B\n1;2\n", OsirisData("x", datetime.now(), "utf-8"))
    assert d.fatal and "missing columns" in d.fatal


def test_parse_date():
    assert parse_date("7-9-2026") == date(2026, 9, 7)
    assert parse_date("2026-09-07") is None
    assert parse_date("31-2-2026") is None


# ---------- data cleaning ----------

def row(code="C1", oid="1", nl_short="Naam", en_short="Name", nl_long="Naam lang", en_long="Name long",
        end="13-11-2026", enrol_end="26-6-2026"):
    return f"{oid};SW;SOCB;Sociologie;{code};{nl_short};{en_short};{nl_long};{en_long};2026;1;7-9-2026;{end};t1;8-6-2026;{enrol_end}\n"


def test_zero_as_english_name_falls_back_to_dutch():
    d = parse(row(en_short="0", en_long="0", nl_long="Islamitische filosofie"))
    c = d.courses["C1"]
    assert c.long_name_en == "" and c.short_name_en == ""
    assert c.display_name == "Islamitische filosofie"
    assert len(d.fixes) == 2 and "placeholder" in d.fixes[0].message


def test_junk_dutch_name_is_dropped():
    d = parse(row(nl_long="Hahahaha ??", en_long="Public Governance"))
    assert d.courses["C1"].long_name_nl == "" and d.courses["C1"].display_name == "Public Governance"


def test_lost_dash_and_stray_digit_are_repaired():
    d = parse(row(en_long="The imprinted brain ? how genes work", nl_short="Rechten in Utrecht", nl_long="4Rechten in Utrecht"))
    c = d.courses["C1"]
    assert c.long_name_en == "The imprinted brain – how genes work"
    assert c.long_name_nl == "Rechten in Utrecht"
    # a question mark that ends a title is real
    assert parse(row(en_long="What is Europe?")).courses["C1"].long_name_en == "What is Europe?"


def test_whitespace_is_normalised():
    d = parse(row(en_long="  Applying  research   methods "))
    assert d.courses["C1"].long_name_en == "Applying research methods"


def test_test_courses_are_left_out():
    d = parse(row(code="202500001", nl_short="Dummy; testcode vervanging", nl_long="Dummy; Nep Cursus", en_long="0")
              + row(code="202500001", oid="1"))
    assert "202500001" not in d.courses
    assert d.rows_rejected == 2 and "Test course" in d.excluded_courses["202500001"]
    # a real course with 'test' in its name stays
    assert "C2" in parse(row(code="C2", nl_long="Test en observatievaardigheden")).courses


def test_name_that_is_only_placeholders_shows_code():
    d = parse(row(nl_short="0", en_short="0", nl_long="0", en_long="0"))
    assert d.courses["C1"].display_name == "C1"


def test_enrolment_after_course_end_is_flagged():
    d = parse(row(end="2-7-2027", enrol_end="31-8-2027"))
    assert any("after the course ends" in i.message for i in d.warnings)
