#!/usr/bin/env bash
# Generic, pinned archive import operator entrypoint. No fixed packet or dates.
set -Eeuo pipefail
umask 077
REV=${1:?expected origin/main SHA}
[[ "$REV" =~ ^[a-f0-9]{40}$ ]]
DIGEST=${2:?verified upload SHA-256}
[[ "$DIGEST" =~ ^[a-f0-9]{64}$ ]]
ACTION=${3:-audit}
if [[ "$ACTION" == candidate-verify ]]; then
    [[ $# == 3 && "$REV" == "$(git rev-parse FETCH_HEAD)" ]]
    git merge-base --is-ancestor "$(git rev-parse origin/main)" "$REV"
    ACTION=verify
    echo CANDIDATE_CHECK_ONLY=YES
else
    test "$REV" = "$(git rev-parse origin/main)"
fi
case "$ACTION" in
    audit|verify|refresh) [[ $# -le 3 ]] ;;
    apply) [[ $# == 4 && "$4" =~ ^[a-f0-9]{64}$ ]] ;;
    *) exit 2 ;;
esac
sudo -v
CODE=$(mktemp -d /tmp/rakurs-replay.XXXXXXXX)
trap 'rm -rf -- "$CODE"' EXIT
# Only source files here. The decoder never receives the import/Web credentials.
git archive "$REV" tests/rakurs_import_replay.py deploy/rakurs/standalone/{__init__,decoder_worker,modbus_wire,mysql_transport,verified_decode,historical_bulk,historical_identity_replay,historical_replay,file_import,jsonl_intake}.py |
    tar -x -C "$CODE"
find "$CODE" -type f -exec chmod 644 {} +
find "$CODE" -type d -exec chmod 755 {} +
ENTRY='import runpy,sys; root=sys.argv.pop(1); sys.path.insert(0,root+"/deploy/rakurs"); runpy.run_path(root+"/tests/rakurs_import_replay.py",run_name="__main__")'
read_import(){
    sudo -n -u rakurs env RAKURS_JSONL_INBOX=/var/lib/rakurs-jsonl-inbox \
        RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
        /var/lib/rakurs/.venv/bin/python -I -B -u -c "$ENTRY" "$CODE" export "$DIGEST" </dev/null
}
recheck(){
    read_import | sudo -n -u rakurs-decoder env RAKURS_MYSQL_REQUIRE_TLS=1 \
        RAKURS_DECODER_PASSWORD_FILE=/etc/rakurs-decoder/mysql_password \
        RAKURS_MYSQL_CA_FILE=/etc/rakurs-decoder/mysql-ca.pem \
        /opt/rakurs-decoder/.venv/bin/python -I -B -u -c "$ENTRY" "$CODE" "$1" "$DIGEST" "${@:2}"
}
echo "REV=$REV MODE=$ACTION"
if [[ "$ACTION" == audit || "$ACTION" == verify ]]; then
    recheck "$ACTION"
    exit
fi
if [[ "$ACTION" == apply ]]; then
    recheck apply "$4"
fi
VERIFIED=$(recheck verify)
printf '%s\n' "$VERIFIED"
echo ARCHIVE_READBACK=PASS
[[ "$ACTION" == refresh ]] || exit 0
DAYS=$(printf '%s\n' "$VERIFIED" | /usr/bin/python3 -c '
import datetime,json,sys
lines=[x.partition("=")[2] for x in sys.stdin if x.startswith("AFFECTED_DAYS=")]
assert len(lines)==1
values=json.loads(lines[0]); assert isinstance(values,list) and 1<=len(values)<=128
assert values==sorted(set(values))
for day in values:
    assert datetime.date.fromisoformat(day).isoformat()==day
    print(day)
')
mapfile -t days <<< "$DAYS"
# Independent derived operations, after a complete archive readback.
rollup(){
    local root=$1 module=$2
    shift 2
    local -a extra=()
    if [[ "$module" == mppt_rollup ]]; then
        extra+=(-p LoadCredential=pv-topology.json:/etc/rakurs/pv-topology.json)
    fi
    sudo -n systemd-run --quiet --wait --pipe --collect --uid=rakurs-rollup \
        --working-directory="$root" -p UMask=0077 -p NoNewPrivileges=yes \
        -p ProtectSystem=strict -p PrivateTmp=yes -p RuntimeMaxSec=240 \
        "${extra[@]}" --setenv="PYTHONPATH=$root/deploy/rakurs:/opt/rakurs-rollup/packages" \
        /usr/bin/python3 -B -S -m "standalone.$module" "$@"
}
calendar(){
    sudo -n -u rakurs env PYTHONPATH=/opt/rakurs PYTHONNOUSERSITE=1 \
        RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
        RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret RAKURS_MYSQL_REQUIRE_TLS=1 \
        RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
        /var/lib/rakurs/.venv/bin/python -B -P -m standalone.daily_report_cache "$@"
}
# Check result payloads as well as process status (e.g. MPPT may emit []).
FAILED=0
stage(){
    local name=$1 day=$2 output
    shift 2
    if output=$("$@"); then
        printf '%s\n' "$output"
        if printf '%s\n' "$output" | /usr/bin/python3 -c '
import json,sys
name,day=sys.argv[1:]
rows=[json.loads(line) for line in sys.stdin if line.strip()]
assert rows
r=rows[-1]
if name in ("site","energy"):
    assert (r["days"] if name=="site" else r["requested_days"])==[day]
    assert not r["check_only"]
    if name=="energy": assert r["state"]=="available"
    s=r["store"]
    assert sum(s[k] for k in ("inserted","updated","unchanged"))==1 and s["older_skipped"]==0
elif name=="mppt":
    assert len(r)==1 and r[0]["date"]==day and r[0]["state"] in ("inserted","updated","unchanged")
else:
    key="site_calendar_days_stored" if name=="site_calendar" else "calendar_days_stored"
    assert r[key]==1 and r["failed_days"]==[]
' "$name" "$day"; then
            echo "DERIVED_STAGE=$name DATE=$day PASS"
            return
        fi
    else
        printf '%s\n' "$output"
    fi
    echo "DERIVED_STAGE=$name DATE=$day FAIL"
    FAILED=$((FAILED+1))
}
for day in "${days[@]}"; do
    stage site "$day" rollup /opt/rakurs-site-rollup site_rollup_refresh --from "$day" --through "$day" --apply
    stage energy "$day" rollup /opt/rakurs-rollup energy_rollup_refresh --from "$day" --through "$day"
    stage mppt "$day" rollup /opt/rakurs-mppt-rollup mppt_rollup refresh --date "$day"
    stage calendar "$day" calendar --calendar-from "$day" --calendar-through "$day"
    stage site_calendar "$day" calendar --site-calendar-from "$day" --site-calendar-through "$day"
done
echo "FAILED_DERIVED_STAGES=$FAILED"
test "$FAILED" -eq 0
echo DERIVED_REFRESH_FINISHED=YES
