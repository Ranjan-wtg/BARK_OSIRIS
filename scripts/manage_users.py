"""Manage back-office users in data/users.json.

  uv run python scripts/manage_users.py add jdoe --role coordinator --departments SOCB,PSYB
  uv run python scripts/manage_users.py add admin --role admin
  uv run python scripts/manage_users.py add j.doe@uu.nl --role coordinator --faculties SW --oidc-only
  uv run python scripts/manage_users.py list
  uv run python scripts/manage_users.py remove jdoe

Passwords are asked interactively (or generated with --generate) and stored as scrypt hashes.
--oidc-only creates an entry without password: the person signs in via OpenID Connect and
gets the rights listed here (the username must match the OIDC username claim).
"""

from __future__ import annotations

import argparse
import getpass
import json
import secrets
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cursusinfo.auth import UserDirectory  # noqa: E402
from cursusinfo.config import Settings  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="add or update a user")
    a.add_argument("username")
    a.add_argument("--role", choices=["admin", "coordinator"], required=True)
    a.add_argument("--name", default="")
    a.add_argument("--departments", default="", help="comma-separated department codes, e.g. SOCB,PSYB")
    a.add_argument("--faculties", default="", help="comma-separated faculty codes, e.g. SW,GW")
    g = a.add_mutually_exclusive_group()
    g.add_argument("--generate", action="store_true", help="generate a random password and print it once")
    g.add_argument("--oidc-only", action="store_true", help="no password; sign in via OpenID Connect only")
    sub.add_parser("list", help="list users (without password hashes)")
    r = sub.add_parser("remove", help="remove a user")
    r.add_argument("username")
    args = p.parse_args()

    directory = UserDirectory(Settings().users_file)
    if args.cmd == "add":
        password = None
        if args.generate:
            password = secrets.token_urlsafe(12)
        elif not args.oidc_only:
            password = getpass.getpass("Password: ")
            if len(password) < 10:
                sys.exit("Use at least 10 characters.")
            if getpass.getpass("Repeat: ") != password:
                sys.exit("Passwords do not match.")
        split = lambda s: [x.strip().upper() for x in s.split(",") if x.strip()]  # noqa: E731
        directory.save_user(args.username.lower(), role=args.role, name=args.name, password=password,
                            departments=split(args.departments), faculties=split(args.faculties))
        print(f"Saved {args.username.lower()} ({args.role}).")
        if args.generate:
            print(f"Generated password (shown once): {password}")
    elif args.cmd == "list":
        for name, u in directory._load().items():
            print(f"{name:20} {u['role']:12} departments={','.join(u.get('departments', [])) or '-'} "
                  f"faculties={','.join(u.get('faculties', [])) or '-'} login={'password' if u.get('password') else 'oidc'}")
    elif args.cmd == "remove":
        data = directory._load()
        if data.pop(args.username.lower(), None) is None:
            sys.exit("No such user.")
        directory.path.write_text(json.dumps({"users": data}, indent=2), encoding="utf-8")
        print("Removed.")


if __name__ == "__main__":
    main()
