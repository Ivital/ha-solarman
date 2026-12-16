#!/usr/bin/env bash
# Standalone, pinned offline tool. Keep source records off disk and out of the log.
set -Eeuo pipefail
umask 077
REV=${1:?expected origin/main SHA}
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$REV" == "$(git rev-parse origin/main)" ]]
DIGEST=d6c865df57474b351c08413ccef5c1815103fc576987f59c83eb2352e8603189
ACTION=${2:-audit}
case "$ACTION" in
    audit|verify|refresh) [[ $# -le 2 ]] ;;
    apply) [[ $# == 3 && "$3" =~ ^[a-f0-9]{64}$ ]] ;;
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
    recheck apply "$3"
fi
recheck verify
echo ARCHIVE_READBACK=PASS
# Calendar dates below belong only to the reviewed December packet.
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
for day in 2026-12-{06..09}; do
    rollup /opt/rakurs-site-rollup site_rollup_refresh --from "$day" --through "$day" --apply
done
day=2026-12-09
rollup /opt/rakurs-rollup energy_rollup_refresh --from "$day" --through "$day"
rollup /opt/rakurs-mppt-rollup mppt_rollup refresh --date "$day"
calendar(){
    sudo -n -u rakurs env PYTHONPATH=/opt/rakurs PYTHONNOUSERSITE=1 \
        RAKURS_DB_USER=rakurs_web RAKURS_DB_PASSWORD_FILE=/etc/rakurs/mysql_password \
        RAKURS_SESSION_SECRET_FILE=/etc/rakurs/session_secret RAKURS_MYSQL_REQUIRE_TLS=1 \
        RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
        /var/lib/rakurs/.venv/bin/python -B -P -m standalone.daily_report_cache "$@"
}
calendar --calendar-from "$day" --calendar-through "$day"
calendar --site-calendar-from "$day" --site-calendar-through "$day"
echo DERIVED_REFRESH_FINISHED=YES
