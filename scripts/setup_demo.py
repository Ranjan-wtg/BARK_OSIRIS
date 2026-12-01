"""Prepare a demo: test users with random passwords, and optionally example course input.

  uv run python scripts/setup_demo.py               # users only
  uv run python scripts/setup_demo.py --examples    # users + 3 example courses

Users created (passwords are random and printed once):
  admin       admin, all courses
  sociologie  coordinator for department SOCB (Sociologie)
  psychologie coordinator for department PSYB (Psychologie)

Example course texts are clearly marked as demo text; they are not real course information.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cursusinfo.auth import UserDirectory  # noqa: E402
from cursusinfo.config import Settings  # noqa: E402
from cursusinfo.osiris import load_osiris_csv  # noqa: E402
from cursusinfo.store import Store  # noqa: E402

DEMO = "[Demo text for the hackathon, not real course information.] "

EXAMPLES = {
    "200300004": {
        "description_en": DEMO + "This course looks at how families in Europe have changed over the last fifty years: "
                          "partnership, fertility, divorce and care between generations. You learn the main theories and "
                          "analyse survey data yourself.",
        "learning_outcomes": ["Explain the main theories of family change", "Analyse family survey data with regression",
                              "Write a short research report"],
        "assessment": "Written exam (60%) and individual research paper (40%).",
        "resources": ["Demo reading list item 1", "Demo reading list item 2"],
        "study_load_ects": "7.5", "level": "bachelor", "teaching_language": "nld", "mode_of_delivery": ["on campus"],
    },
    "200300007": {
        "description_en": DEMO + "An introduction to sociology: how societies are organised, why inequality persists, "
                          "and how sociologists study social behaviour with data.",
        "learning_outcomes": ["Describe core sociological concepts", "Apply sociological theories to current issues"],
        "assessment": "Two written exams (50% each).",
        "resources": ["Demo textbook"],
        "study_load_ects": "7.5", "level": "bachelor", "teaching_language": "nld", "mode_of_delivery": ["on campus", "hybrid"],
    },
    "200300022": {
        "description_en": DEMO + "A hands-on practical in data analysis: cleaning a real dataset, choosing the right "
                          "analysis, and reporting the results clearly.",
        "learning_outcomes": ["Prepare a dataset for analysis", "Choose and run suitable statistical tests"],
        "assessment": "Weekly assignments (40%) and final data report (60%).",
        "study_load_ects": "5", "level": "bachelor", "teaching_language": "eng", "mode_of_delivery": ["on campus"],
    },
}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--examples", action="store_true", help="also publish 3 example courses (marked as demo text)")
    args = p.parse_args()
    s = Settings()
    users = UserDirectory(s.users_file)
    print("Demo users (passwords shown once, store them somewhere safe):")
    for username, role, depts in [("admin", "admin", []), ("sociologie", "coordinator", ["SOCB"]),
                                  ("psychologie", "coordinator", ["PSYB"])]:
        pw = secrets.token_urlsafe(9)
        users.save_user(username, role=role, name=username.capitalize(), password=pw, departments=depts)
        print(f"  {username:12} {pw:16} {role}{' for ' + ','.join(depts) if depts else ''}")
    if args.examples:
        osiris = load_osiris_csv(s.osiris_csv)
        store = Store(s.database)
        for code, data in EXAMPLES.items():
            if code not in osiris.courses:
                print(f"  skipped {code}: not in the Osiris file")
                continue
            full = {"name_en": "", "name_nl": "", "description_nl": "", "resources": [], "mode_of_delivery": [], **data}
            store.submit(code, full, "sociologie")
            print(f"  published example course {code}")


if __name__ == "__main__":
    main()
