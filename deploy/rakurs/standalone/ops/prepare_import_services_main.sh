#!/usr/bin/env bash
# First install only. Do not enable/start worker, socket or web API here.
set -Eeuo pipefail
umask 077
P=deploy/rakurs/standalone
if [[ ${1:-} != --root ]]; then
    REV=${1:?main SHA}; RELEASE=${2:?release gate}; INFRA=${3:?infrastructure run}
    [[ $# == 3 && "$REV" =~ ^[a-f0-9]{40}$ && "$RELEASE" =~ ^[0-9]+$ && "$INFRA" =~ ^[0-9]+$ ]]
    git fetch origin main
    [[ "$(git rev-parse origin/main)" == "$REV" ]]
    for spec in "$RELEASE:RAKURS release gate" "$INFRA:RAKURS infrastructure and protocol"; do
        id=${spec%%:*}; name=${spec#*:}
        result=$(gh run view "$id" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        [[ "$result" == "$name|$REV|main|push|completed|success" ]]
    done
    sudo -v
    git show "$REV:$P/ops/prepare_import_services_main.sh" |
        sudo -n flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$PWD" "$(id -un)" "$REV"
    exit
fi
[[ $# == 4 && $EUID == 0 ]]
REPO=$2 OPERATOR=$3 REV=$4
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
[[ "$REV" =~ ^[a-f0-9]{40}$ && "$(gituser rev-parse origin/main)" == "$REV" ]]
W=/opt/rakurs-import-worker D=/opt/rakurs-import-dispatch
WE=/etc/rakurs-import-worker DE=/etc/rakurs-import-dispatch
API=/etc/rakurs/import_api_password
ACCOUNT=rakurs-import-worker
UNITS=(rakurs-import-worker.service rakurs-import-worker.timer rakurs-import-dispatch.service rakurs-import-dispatch.socket)
CORE=(rakurs-standalone.service rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
identity(){ systemctl show "${CORE[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic; }
for p in "$W" "$D" "$WE" "$DE" "$API"; do [[ ! -e "$p" && ! -L "$p" ]]; done
! getent passwd "$ACCOUNT" >/dev/null
! getent group "$ACCOUNT" >/dev/null
for u in "${UNITS[@]}"; do
    [[ ! -e "/etc/systemd/system/$u" && ! -L "/etc/systemd/system/$u" ]]
    [[ "$(systemctl show "$u" -p LoadState --value)" == not-found ]]
done
for u in "${CORE[@]}"; do systemctl is-active --quiet "$u"; done
[[ "$(realpath /etc/rakurs)" == /etc/rakurs && "$(realpath /opt)" == /opt ]]
PACK=/opt/rakurs-rollup/packages
[[ "$(realpath "$PACK")" == "$PACK" ]]
# Reject symlinks, special files, non-root ownership and mutable code.
[[ -z "$(find "$PACK" \( ! -user root -o -perm /022 -o \( ! -type f -a ! -type d \) \) -print -quit)" ]]
BEFORE=$(identity)
CREATED_USER=0
COMMITTED=0
finish(){
    rc=$?
    trap - EXIT INT TERM
    if [[ "$COMMITTED" == 0 ]]; then
        set +e
        # No services are started by this script. Remove only first-install paths.
        for u in "${UNITS[@]}"; do rm -f -- "/etc/systemd/system/$u"; done
        rm -rf -- "$W" "$D" "$WE" "$DE"
        rm -f -- "$API"
        if [[ "$CREATED_USER" == 1 ]]; then userdel "$ACCOUNT" || rc=1; fi
        systemctl daemon-reload || rc=1
        echo IMPORT_SERVICE_PREPARE_ROLLBACK=YES
        rc=1
    fi
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$ACCOUNT"
CREATED_USER=1
install -d -m 0755 "$W" "$D" "$WE" "$DE"
for root in "$W" "$D"; do
    gituser archive "$REV" "$P"/{__init__,decoder_worker,modbus_wire,mysql_transport,verified_decode,historical_bulk,historical_identity_replay,historical_replay,file_import,jsonl_intake,import_jobs,import_worker,import_worker_service,import_dispatch,import_job_api}.py tests/rakurs_import_replay.py tests/rakurs_import_credentials_probe.py |
        tar -x -C "$root"
    chown -R root:root "$root"
    find "$root" -type d -exec chmod 755 {} +
    find "$root" -type f -exec chmod 644 {} +
done
# Copy audited installed dependencies; no existing ACL/group change.
cp -a -- "$PACK" "$W/packages"
chown -R root:root "$W/packages"
find "$W/packages" -type d -exec chmod 755 {} +
find "$W/packages" -type f -exec chmod a+r,go-w {} +
for dst in "$WE" "$DE"; do
    install -o root -g root -m 0644 /etc/rakurs/mysql-ca.pem "$dst/mysql-ca.pem"
done
secret(){
    local label=$1 target=$2 owner=$3 password
    IFS= read -r -s -p "$label: " password </dev/tty
    printf '\n' >/dev/tty
    [[ -n "$password" && "${#password}" -le 1024 ]]
    (set -o noclobber; printf '%s' "$password" > "$target")
    unset password
    chown "$owner" "$target"
    chmod 600 "$target"
}
secret 'MySQL rakurs_import_worker' "$WE/mysql_password" root:root
secret 'MySQL rakurs_import_dispatch' "$DE/mysql_password" root:root
secret 'MySQL rakurs_import_api' "$API" rakurs:rakurs
for u in "${UNITS[@]}"; do
    gituser show "$REV:$P/ops/systemd/$u" > "/etc/systemd/system/$u"
    chmod 644 "/etc/systemd/system/$u"
done
systemd-analyze verify "${UNITS[@]/#//etc/systemd/system/}"
systemctl daemon-reload
# Validate the exact identities and permissions, without claiming any jobs.
probe(){
    local mode=$1 uid=$2 root=$3 credential=$4 ca=$5
    sudo -n systemd-run --quiet --wait --pipe --collect --uid="$uid" \
        -p UMask=0077 -p NoNewPrivileges=yes -p ProtectSystem=strict -p PrivateTmp=yes \
        -p RuntimeMaxSec=30 -p "LoadCredential=$credential" \
        --setenv=RAKURS_MYSQL_REQUIRE_TLS=1 --setenv="RAKURS_MYSQL_CA_FILE=$ca" \
        --setenv="PYTHONPATH=$root/deploy/rakurs:$W/packages" \
        /usr/bin/python3 -B -S "$root/tests/rakurs_import_credentials_probe.py" "$mode"
}
probe worker "$ACCOUNT" "$W" "queue-password:$WE/mysql_password" "$WE/mysql-ca.pem"
probe dispatch root "$D" "dispatch-password:$DE/mysql_password" "$DE/mysql-ca.pem"
runuser -u rakurs -- env PYTHONPATH="$W/deploy/rakurs" RAKURS_MYSQL_REQUIRE_TLS=1 \
    RAKURS_MYSQL_CA_FILE=/etc/rakurs/mysql-ca.pem \
    /var/lib/rakurs/.venv/bin/python -B -P "$W/tests/rakurs_import_credentials_probe.py" api
for u in "${UNITS[@]}"; do
    [[ "$(systemctl show "$u" -p ActiveState --value)" == inactive ]]
    # Static services have no [Install] section; is-enabled returns 0 for static.
    # Only disabled activation units and static service units are allowed.
    state=$(systemctl is-enabled "$u" 2>/dev/null || true)
    case "$u:$state" in
        rakurs-import-worker.service:static|rakurs-import-dispatch.service:static|rakurs-import-worker.timer:disabled|rakurs-import-dispatch.socket:disabled) ;;
        *) echo "UNEXPECTED_ENABLE_STATE=$u:$state"; exit 1 ;;
    esac
done
[[ "$(identity)" == "$BEFORE" ]]
COMMITTED=1
echo IMPORT_SERVICE_PREPARE=PASS
echo NEW_UNITS_STARTED=0 NEW_UNITS_ENABLED=0 WEB_RESTART=NO ARCHIVE_WRITES=0
