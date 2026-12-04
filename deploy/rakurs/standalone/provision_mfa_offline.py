#!/usr/bin/env python3
"""Generate a new enrollment offline. Does not connect to any database."""
import argparse
import base64
import os
import secrets
import sys
from pathlib import Path

from standalone import mfa


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user-id",type=int,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if not 1 <= args.user_id <= 2**64-1:
        parser.error("Invalid user ID")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        parser.error("Use a private interactive terminal; do not redirect or log recovery codes")
    secret=secrets.token_bytes(20)
    codes=[secrets.token_hex(16) for _ in range(10)]
    token=mfa.cipher().encrypt(secret).hex()
    uid=args.user_id
    statements=["START TRANSACTION;",
        "INSERT INTO rakurs_user_mfa(user_id,secret_ciphertext) "
        f"SELECT id,UNHEX('{token}') FROM rakurs_users WHERE id={uid} AND role='admin' AND is_active=1;",
        *[f"INSERT INTO rakurs_mfa_recovery(user_id,code_hash) SELECT user_id,'{mfa.recovery_digest(code)}' "
          f"FROM rakurs_user_mfa WHERE user_id={uid};" for code in codes],
        f"UPDATE rakurs_users SET session_version=session_version+1 WHERE id={uid} "
        "AND role='admin' AND is_active=1;",
        "COMMIT;",
        f"SELECT user_id,last_used_step FROM rakurs_user_mfa WHERE user_id={uid};"]
    fd=os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,"w",encoding="ascii") as out:
        out.write("\n".join(statements)+"\n")
    print("Enrollment SQL created; apply as DBA only after checking active administrator ID.")
    print("Authenticator manual secret (SHA1, 6 digits, 30 seconds):")
    print(base64.b32encode(secret).decode("ascii"))
    print("Store these one-time recovery codes offline; they will not be displayed again:")
    for code in codes:print(code)


if __name__=="__main__":
    main()
