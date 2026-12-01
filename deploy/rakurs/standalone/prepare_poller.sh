#!/usr/bin/env bash
# Install only the disabled service and a dedicated unprivileged identity.
# Never start the agent, provision database credentials, create commissioning
# markers, grant DB rights, or make connections to equipment.
set -Eeuo pipefail
umask 077

mode="${1:---check}"
[[ "$mode" == "--check" || "$mode" == "--prepare" ]] || {
    echo "Usage: $0 [--check | --prepare --git-ref FULL_SHA]" >&2
    exit 2
}
root="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
relative=deploy/rakurs/standalone
head="$(git -C "$root" rev-parse HEAD)"
unit=/etc/systemd/system/rakurs-poller.service
marker=/etc/rakurs/poller-commissioned

echo "RELEASE_SHA=$head"
echo "MODE=$mode"
echo "=== Dedicated service prerequisites ==="
for file in "$unit" "$marker" /etc/rakurs/poller_mysql_password /etc/rakurs/mysql-ca.pem; do
    if [[ -e "$file" || -L "$file" ]]; then
        echo "PRESENT=$file"
    else
        echo "MISSING=$file"
    fi
done
if getent passwd rakurs-poller >/dev/null; then
    echo "POLLER_USER=PRESENT"
else
    echo "POLLER_USER=MISSING"
fi
if [[ "$mode" == "--check" ]]; then
    [[ $# -le 1 ]] || exit 2
    echo "POLLER_PREPARATION_CHECK=COMPLETE"
    echo "SERVICE_STARTED=NO MODBUS_COMMANDS=0 MYSQL_WRITES=0"
    exit 0
fi
[[ $# == 3 && "$2" == "--git-ref" && "$3" =~ ^[0-9a-f]{40}$ && "$3" == "$head" ]] || {
    echo "Exact reviewed checkout SHA required" >&2
    exit 2
}
[[ -z "$(git -C "$root" status --porcelain --untracked-files=no)" ]] || {
    echo "Tracked checkout modifications are not allowed" >&2
    exit 1
}
[[ "$(id -u)" != 0 ]] || {
    echo "Run as checkout owner; sudo is used only for privileged preparation" >&2
    exit 1
}
sudo -v
# Refuse any pre-existing service, drop-in or commissioning marker. Do not
# rewrite an existing operational installation or alter its enablement.
for path in "$unit" "$unit.d" "$marker"; do
    if sudo test -e "$path" || sudo test -L "$path"; then
        echo "Existing installation or commissioning state: $path" >&2
        exit 1
    fi
done
state="$(systemctl show rakurs-poller.service -p LoadState --value)"
[[ "$state" == "not-found" ]] || {
    echo "Existing unit resolved by systemd: $state" >&2
    exit 1
}
# Verify the already deployed worker matches the reviewed checkout. No code
# deployment is performed here.
for file in poll_worker.py candidate_capture.py register_decoder.py modbus_archive.py modbus_wire.py config_api.py mysql_transport.py; do
    cmp -s "$root/$relative/$file" "/opt/rakurs/standalone/$file" || {
        echo "Installed worker mismatch: $file; deploy reviewed release first" >&2
        exit 1
    }
done
[[ -x /var/lib/rakurs/.venv/bin/python ]] || {
    echo "Existing application Python environment unavailable" >&2
    exit 1
}
if getent passwd rakurs-poller >/dev/null || getent group rakurs-poller >/dev/null; then
    echo "Existing poller identity requires manual inspection" >&2
    exit 1
fi
tmp="$(mktemp)"
created_user=0
created_unit=0
complete=0
cleanup() {
    rc=$?
    trap - EXIT
    rm -f "$tmp"
    if [[ "$complete" == 0 ]]; then
        # Only remove objects created by this invocation; never touch
        # an existing account, credential, database, or commissioning state.
        if [[ "$created_unit" == 1 ]]; then
            sudo rm -f "$unit" || true
            sudo systemctl daemon-reload || true
        fi
        if [[ "$created_user" == 1 ]]; then
            sudo userdel rakurs-poller || true
        fi
        echo "POLLER_PREPARATION_FAILED=YES" >&2
    fi
    exit "$rc"
}
trap cleanup EXIT
git -C "$root" show "$head:$relative/rakurs-poller.service" > "$tmp"
sudo useradd --system --user-group --no-create-home --home-dir /nonexistent \
    --shell /usr/sbin/nologin rakurs-poller
created_user=1
# Validate actual file access as the new identity before installing a unit.
sudo -u rakurs-poller env PYTHONPATH=/opt/rakurs \
    /var/lib/rakurs/.venv/bin/python -m standalone.poll_worker
sudo install -o root -g root -m 0644 "$tmp" "$unit"
created_unit=1
sudo systemctl daemon-reload
[[ "$(systemctl show rakurs-poller.service -p ActiveState --value)" == inactive ]]
[[ "$(systemctl show rakurs-poller.service -p UnitFileState --value)" == disabled ]]
sudo test ! -e "$marker"
complete=1
echo "POLLER_PREPARED=YES"
echo "SERVICE_ENABLED=NO SERVICE_STARTED=NO COMMISSIONED=NO"
echo "MODBUS_COMMANDS=0 MYSQL_WRITES=0"
echo "NEXT=DEDICATED_MYSQL_ACCOUNT_AND_VERIFIED_TLS"
