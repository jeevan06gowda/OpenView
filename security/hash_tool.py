"""CLI helper to generate bcrypt password hashes for the config file.

Usage::

    python -m security.hash_tool 'my-password'
    python -m security.hash_tool            # prompts securely (no echo)

Paste the printed hash into the ``password_hash`` field of a user in your
clusters.yaml (or inject it via an environment variable).
"""

from __future__ import annotations

import getpass
import sys

from .passwords import hash_password


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        password = argv[0]
    else:
        password = getpass.getpass("Password: ")
        confirm = getpass.getpass("Confirm:  ")
        if password != confirm:
            print("Passwords do not match.", file=sys.stderr)
            return 1
    if not password:
        print("Password cannot be empty.", file=sys.stderr)
        return 1
    print(hash_password(password))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
