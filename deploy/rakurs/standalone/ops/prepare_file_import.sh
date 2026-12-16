#!/usr/bin/env bash
# Called only from the pinned main deploy after both CI checks.
set -Eeuo pipefail
umask 077
[[ $EUID == 0 ]]
PY=/var/lib/rakurs/.venv/bin/python
CA=/etc/rakurs/mysql-ca.pem
TARGET=/etc/rakurs/import_password
[[ -f "$CA" && ! -L "$CA" && ! -L "$TARGET" ]]
[[ "$(realpath /etc/rakurs)" == /etc/rakurs ]]
TEMP=
cleanup_import_secret(){ if [[ -n "$TEMP" ]]; then rm -f -- "$TEMP"; fi; }
trap cleanup_import_secret EXIT
if [[ -f "$TARGET" ]]; then
    SECRET=$TARGET
    [[ $(stat -c '%U:%a:%h' "$SECRET") == rakurs:600:1 ]]
else
    TEMP=$(mktemp /etc/rakurs/.import-XXXXXXXX)
    SECRET=$TEMP
    IFS= read -r -s -p 'Пароль MySQL rakurs_import (введення приховане): ' password </dev/tty
    printf '\n' >/dev/tty
    [[ -n "$password" ]]
    printf '%s' "$password" > "$TEMP"
    unset password
    chown rakurs:rakurs "$TEMP"
fi
runuser -u rakurs -- env RAKURS_MYSQL_CA_FILE="$CA" "$PY" -I -B - "$SECRET" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, '/opt/rakurs')
from standalone.mysql_transport import VerifiedTLSConnection, mysql_tls_options
db = VerifiedTLSConnection(host='192.168.5.30', database='rakurs', user='rakurs_import',
    password=Path(sys.argv[1]).read_text().rstrip('\r\n'), autocommit=False, connect_timeout=5,
    read_timeout=10, write_timeout=10, **mysql_tls_options(require_verified=True))
try:
    with db.cursor() as cur:
        cur.execute('SELECT CURRENT_USER()')
        if cur.fetchone()[0] != 'rakurs_import@192.168.5.31':
            raise SystemExit('IMPORT_ACCOUNT_MISMATCH')
        cur.execute("SELECT TABLE_NAME,ENGINE FROM information_schema.TABLES WHERE TABLE_SCHEMA='rakurs' "
                    "AND TABLE_NAME IN ('rakurs_import_batches','rakurs_import_values')")
        if dict(cur.fetchall()) != {'rakurs_import_batches':'InnoDB', 'rakurs_import_values':'InnoDB'}:
            raise SystemExit('IMPORT_TABLES_MISSING_OR_UNSAFE')
        for table in ('rakurs_import_batches','rakurs_import_values'):
            cur.execute("SELECT PRIVILEGE_TYPE FROM information_schema.TABLE_PRIVILEGES "
                        "WHERE TABLE_SCHEMA='rakurs' AND TABLE_NAME=%s AND GRANTEE=%s",
                        (table, "'rakurs_import'@'192.168.5.31'"))
            if {row[0] for row in cur.fetchall()} != {'SELECT','INSERT'}:
                raise SystemExit('IMPORT_GRANTS_MISMATCH')
finally:
    db.close()
print('IMPORT_TLS_TABLES_AND_GRANTS=PASS')
PY
check_import_xlsx(){
    runuser -u rakurs -- "$PY" -I -B - <<'CHECK_XLSX'
from io import BytesIO
from importlib.metadata import version
import openpyxl
from openpyxl.xml import DEFUSEDXML
from defusedxml.ElementTree import fromstring
from et_xmlfile import xmlfile

if not DEFUSEDXML or not openpyxl.DEFUSEDXML:
    raise SystemExit('XLSX_XML_PROTECTION_DISABLED')
for name, expected in [('openpyxl', '3.1.5'), ('defusedxml', '0.7.1'), ('et-xmlfile', '2.0.0')]:
    if version(name) != expected:
        raise SystemExit('XLSX_VERSION_MISMATCH=' + name)
buf = BytesIO()
book = openpyxl.Workbook()
book.active.append(['PV', 0])
book.save(buf)
buf.seek(0)
loaded = openpyxl.load_workbook(buf, read_only=True, keep_links=False)
try:
    if next(loaded.active.values) != ('PV', 0):
        raise SystemExit('XLSX_ROUNDTRIP_FAILED')
finally:
    loaded.close()
CHECK_XLSX
}
if ! check_import_xlsx >/dev/null 2>&1; then
    echo IMPORT_XLSX_REPAIR=START
    # The surrounding 077 protects passwords. Only public package files
    # need to be readable by the unprivileged web service.
    (
        umask 022
        "$PY" -I -m pip install --only-binary=:all: --force-reinstall --no-deps \
            openpyxl==3.1.5 defusedxml==0.7.1 et-xmlfile==2.0.0
    )
    check_import_xlsx
fi
echo IMPORT_XLSX_AS_RAKURS=PASS
if [[ -n "$TEMP" ]]; then ln "$TEMP" "$TARGET"; fi
echo IMPORT_PREPARED=PASS
