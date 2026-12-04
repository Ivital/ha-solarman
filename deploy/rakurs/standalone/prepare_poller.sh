#!/usr/bin/env bash
# Install only the disabled service and a dedicated unprivileged identity.
# Never start the agent, provision database credentials, create commissioning
# markers, grant DB rights, or make connections to equipment.
set -Eeuo pipefail
umask 077

mode="${1:---check}"
[[ "$mode" == "--check" || "$mode" == "--prepare" ]] || {
    echo "Usage: $0 [--check | --prepare --git-ref FULL_SHA --wheelhouse DIRECTORY]" >&2
    exit 2
}
root="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
relative=deploy/rakurs/standalone
head="$(git -C "$root" rev-parse HEAD)"
unit=/etc/systemd/system/rakurs-poller.service
marker=/etc/rakurs-poller/commissioned
runtime=/opt/rakurs-poller
config=/etc/rakurs-poller
legacy_marker=/etc/rakurs/poller-commissioned

echo "RELEASE_SHA=$head"
echo "MODE=$mode"
echo "=== Dedicated service prerequisites ==="
for file in "$unit" "$runtime" "$config" "$marker" "$config/mysql_password" "$config/mysql-ca.pem"; do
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
[[ $# == 5 && "$2" == "--git-ref" && "$3" =~ ^[0-9a-f]{40}$ && "$3" == "$head" && "$4" == "--wheelhouse" ]] || {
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
wheelhouse="$(realpath -e "$5")"
[[ -d "$wheelhouse" ]] || exit 2
sudo -v
# Refuse any pre-existing service, drop-in or commissioning marker. Do not
# rewrite an existing operational installation or alter its enablement.
for path in "$unit" "$unit.d" "$marker" "$legacy_marker" "$runtime" "$config" /etc/rakurs/poller_mysql_password; do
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
modules=(__init__.py poll_worker.py candidate_capture.py full_register_scan.py raw_register_events.py register_decoder.py modbus_archive.py modbus_wire.py config_api.py mysql_transport.py)
for file in "${modules[@]}"; do
    sudo cmp -s "$root/$relative/$file" "/opt/rakurs/standalone/$file" || {
        echo "Installed worker mismatch: $file; deploy reviewed release first" >&2
        exit 1
    }
done
if getent passwd rakurs-poller >/dev/null || getent group rakurs-poller >/dev/null; then
    echo "Existing poller identity requires manual inspection" >&2
    exit 1
fi
tmpdir="$(mktemp -d)"
tmp="$tmpdir/unit"
created_user=0
created_unit=0
created_runtime=0
created_config=0
complete=0
cleanup() {
    rc=$?
    trap - EXIT
    rm -rf -- "$tmpdir"
    if [[ "$complete" == 0 ]]; then
        # Only remove objects created by this invocation; never touch
        # an existing account, credential, database, or commissioning state.
        if [[ "$created_unit" == 1 ]]; then
            sudo rm -f "$unit" || true
            sudo systemctl daemon-reload || true
        fi
        if [[ "$created_config" == 1 ]]; then
            sudo rm -rf -- "$config" || true
        fi
        if [[ "$created_runtime" == 1 ]]; then
            sudo rm -rf -- "$runtime" || true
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
# No membership of the rakurs web group, no shared writable venv.
sudo mkdir -m 0755 "$runtime"
created_runtime=1
sudo install -d -o root -g root -m 0755 "$runtime/standalone"
for file in "${modules[@]}" requirements.txt provision_mysql_ingest.py; do
    git -C "$root" show "$head:$relative/$file" > "$tmp.module"
    sudo install -o root -g root -m 0644 "$tmp.module" "$runtime/standalone/$file"
done
rm -f "$tmp.module"
printf '%s\n' "$head" | sudo tee "$runtime/release.git-sha" >/dev/null
sudo chmod 0644 "$runtime/release.git-sha"
# Wheelhouse is supplied explicitly by the operator. No index, source builds
# or network access; dependencies must be available as compatible wheels.
sudo /usr/bin/python3 -m venv "$runtime/.venv"
sudo "$runtime/.venv/bin/python" -m pip --isolated install --no-index \
    --only-binary=:all: --find-links "$wheelhouse" \
    -r "$runtime/standalone/requirements.txt"
# umask 077 also affects root-created venv directories and wheel files.
# This runtime contains code only, never credentials. Restore read/traverse
# access for the unprivileged poller while denying group/other writes.
sudo chmod -R a+rX,go-w "$runtime"
sudo -u rakurs-poller test -x "$runtime/.venv/bin/python"
sudo -u rakurs-poller test ! -w "$runtime"
sudo -u rakurs-poller test ! -w "$runtime/.venv"
sudo mkdir -m 0750 "$config"
created_config=1
sudo chown root:rakurs-poller "$config"
sudo -u rakurs-poller env PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$runtime" \
    "$runtime/.venv/bin/python" -m standalone.poll_worker
if sudo -u rakurs-poller test -r /etc/rakurs/mysql_password || \
   sudo -u rakurs-poller test -r /etc/rakurs/session_secret; then
    echo "Unexpected access to web credentials" >&2
    exit 1
fi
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
