#!/usr/bin/env python3
"""Actual TLS connections to disposable CI servers only; never production."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pymysql

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy/rakurs"))
from standalone.mysql_transport import mysql_connect, mysql_tls_options

def main():
    ca, wrong_ca = map(str, sys.argv[1:3])
    options = dict(user="tls_fixture", password="tls-fixture-only", database="tls_fixture",
                   connect_timeout=3, read_timeout=5, write_timeout=5)


    def rejected(host, port, expected=None):
        try:
            connection = mysql_connect(host=host, port=port, **options)
        except (pymysql.MySQLError, OSError) as exc:
            if expected is not None:
                assert expected in str(exc), str(exc)
        else:
            connection.close()
            raise AssertionError("Connection accepted despite invalid TLS requirements")


    with patch.dict(os.environ, {"RAKURS_MYSQL_REQUIRE_TLS": "1", "RAKURS_MYSQL_CA_FILE": ca}):
        with mysql_connect(host="127.0.0.1", port=3309, **options) as db:
            with db.cursor() as cur:
                cur.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")
                assert cur.fetchone()[1], "No negotiated cipher"
        print("MYSQL_TLS_CA_IP_SAN_AND_CIPHER=PASS")
        rejected("localhost", 3309)
        print("MYSQL_TLS_WRONG_IDENTITY=PASS")
        rejected("127.0.0.1", 3310, "server did not offer SSL")
        print("MYSQL_TLS_DOWNGRADE_REJECTED_BEFORE_AUTH=PASS")

    with patch.dict(os.environ, {"RAKURS_MYSQL_REQUIRE_TLS": "1", "RAKURS_MYSQL_CA_FILE": wrong_ca}):
        rejected("127.0.0.1", 3309)
        print("MYSQL_TLS_UNTRUSTED_CA=PASS")

    for policy, location in [("1", ""), ("invalid", ca)]:
        with patch.dict(os.environ, {"RAKURS_MYSQL_REQUIRE_TLS": policy, "RAKURS_MYSQL_CA_FILE": location}):
            try:
                mysql_tls_options()
            except RuntimeError:
                pass
            else:
                raise AssertionError("Unsafe policy accepted")
    print("MYSQL_TLS_POLICY_FAIL_CLOSED=PASS")


if __name__ == "__main__":
    main()
