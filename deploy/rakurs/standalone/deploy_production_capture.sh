#!/usr/bin/env bash
# Single site-specific production rollout, after merge and verified CI.
# Raw-only collection; decoder starts idle until approved bindings exist.
set -Eeuo pipefail
umask 077
MODE="${1:---check}"
EXPECTED="${2:-}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(git -C "$HERE" rev-parse --show-toplevel)"
cd "$ROOT"
HEAD="$(git rev-parse HEAD)"
test "$MODE" = --check || test "$MODE" = --apply
test -z "$(git status --porcelain --untracked-files=no)"
P=/opt/rakurs-poller
D=/opt/rakurs-decoder
C=/etc/rakurs-decoder
DROP=/etc/systemd/system/rakurs-poller.service.d/95-production-capture.conf
UNIT=/etc/systemd/system/rakurs-decoder.service
FILES=(__init__.py poll_worker.py candidate_capture.py full_register_scan.py raw_register_events.py register_decoder.py modbus_archive.py modbus_wire.py config_api.py mysql_transport.py)
DECODER=(__init__.py decoder_worker.py verified_decode.py modbus_wire.py mysql_transport.py)
bash "$HERE/deploy_parallel_ui.sh" --check
for f in "${FILES[@]}" "${DECODER[@]}" production_migrate.py commission_production_pair.py; do
  test -s "$HERE/$f" || [[ "$f" == "__init__.py" && -f "$HERE/$f" ]]
done
if [[ "$MODE" == --check ]]; then
  echo "PRODUCTION_CAPTURE_PREFLIGHT=PASS"
  exit 0
fi
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ && "$HEAD" == "$EXPECTED" ]]
REMOTE="$(git ls-remote --exit-code origin refs/heads/feature/deye-trb145-monitoring | awk '{print $1}')"
test "$REMOTE" = "$HEAD"
sudo -v
# This installer intentionally requires the known stopped commissioning state.
# Do not silently take over an already running collection service.
test "$(systemctl show rakurs-poller.service -p ActiveState --value)" = inactive
test "$(systemctl show rakurs-poller.service -p UnitFileState --value)" = disabled
getent passwd rakurs-poller >/dev/null
sudo test -r /etc/rakurs-poller/mysql-ca.pem
sudo test -f /etc/rakurs-poller/mysql_password
sudo test -x "$P/.venv/bin/python"
for path in "$D" "$C" "$UNIT" "$DROP" /etc/rakurs-poller/commissioned; do
  if sudo test -e "$path" || sudo test -L "$path"; then
    echo "STOP: Existing deployment object $path; inspect state before rerun" >&2
    exit 1
  fi
done
if getent passwd rakurs-decoder >/dev/null || getent group rakurs-decoder >/dev/null; then
  echo "STOP: Existing decoder identity" >&2; exit 1
fi
echo "Confirm exact release CI 5/5, verified full MySQL backup and no other RS485 master."
read -r -p "Type DEPLOY-PHYSICAL: " answer </dev/tty
[[ "$answer" == DEPLOY-PHYSICAL ]]
BACKUP="$(sudo mktemp -d /var/backups/rakurs-production-XXXXXXXX)"
echo "BACKUP=$BACKUP"
sudo cp -a "$P/standalone" "$BACKUP/poller-standalone"
sudo cp -a "$P/release.git-sha" "$BACKUP/poller-release.git-sha"
sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin rakurs-decoder
sudo install -d -o root -g rakurs-decoder -m 0750 "$C"
sudo install -o root -g rakurs-decoder -m 0640 /etc/rakurs-poller/mysql-ca.pem "$C/mysql-ca.pem"
sudo install -d -o root -g root -m 0755 "$D/standalone"
# Copy only the already installed pure Python PyMySQL package into a fresh
# isolated venv. No network, shared writable interpreter or credential access.
sudo /usr/bin/python3 -m venv --without-pip "$D/.venv"
PSITE="$(sudo "$P/.venv/bin/python" -c 'import pathlib,pymysql; print(pathlib.Path(pymysql.__file__).resolve().parent)')"
DSITE="$(sudo "$D/.venv/bin/python" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
[[ "$PSITE" == "$P/.venv/"* && "$DSITE" == "$D/.venv/"* ]]
sudo cp -a "$PSITE" "$DSITE/"
sudo chmod -R a+rX,go-w "$D"
for f in "${DECODER[@]}"; do
  sudo install -o root -g root -m 0644 "$HERE/$f" "$D/standalone/$f"
done
sudo -u rakurs-decoder env PYTHONPATH="$D" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 "$D/.venv/bin/python" -m standalone.decoder_worker
# Run additive SQL migrations and create the separate TLS account.
sudo env PYTHONPATH="$HERE/.." PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs-poller/mysql-ca.pem \
  "$P/.venv/bin/python" -m standalone.production_migrate --apply
# The web deployment has its own atomic rollback and acceptance procedure.
bash "$HERE/deploy_parallel_ui.sh" --apply
# Commission the EXISTING pair with fresh wire-verified serials; automatic
# collection remains off until the operator starts it from the web controls.
sudo env PYTHONPATH="$HERE/.." PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 \
  RAKURS_MYSQL_REQUIRE_TLS=1 RAKURS_MYSQL_CA_FILE=/etc/rakurs-poller/mysql-ca.pem \
  "$P/.venv/bin/python" -m standalone.commission_production_pair
# A failed service activation stops both services. Additive schema and any real
# data are retained; do not drop tables or restore synthetic history.
success=0
finish() {
  rc=$?
  if [[ "$success" != 1 ]]; then
    sudo systemctl disable --now rakurs-poller.service rakurs-decoder.service || true
    echo "ACTIVATION_FAILED: inspect $BACKUP and the additive migration; polling switch was left OFF" >&2
  fi
  exit "$rc"
}
trap finish EXIT
for f in "${FILES[@]}"; do
  sudo install -o root -g root -m 0644 "$HERE/$f" "$P/standalone/$f"
  sudo cmp "$HERE/$f" "$P/standalone/$f"
done
printf '%s\n' "$HEAD" | sudo tee "$P/release.git-sha" >/dev/null
sudo chmod 0644 "$P/release.git-sha"
sudo -u rakurs-poller env PYTHONPATH="$P" PYTHONNOUSERSITE=1 PYTHONDONTWRITEBYTECODE=1 "$P/.venv/bin/python" -m standalone.poll_worker
sudo install -d -m 0755 "$(dirname "$DROP")"
sudo tee "$DROP" >/dev/null <<'CONF'
[Service]
Environment=RAKURS_ALLOWED_GATEWAY_IPS=192.168.89.106
Environment=RAKURS_RAW_GROUP_CAPTURE_APPROVED=YES
Environment=RAKURS_FULL_REGISTER_SCAN_APPROVED=YES
Environment=RAKURS_RAW_REGISTER_EVENTS_APPROVED=YES
IPAddressDeny=any
IPAddressAllow=192.168.5.30/32 192.168.89.106/32
ExecStart=
ExecStart=/opt/rakurs-poller/.venv/bin/python -m standalone.poll_worker --run --raw-groups
CONF
sudo chmod 0644 "$DROP"
sudo install -o root -g root -m 0644 "$HERE/rakurs-decoder.service" "$UNIT"
for m in /etc/rakurs-poller/commissioned "$C/commissioned"; do
  printf 'Release=%s\nPhysical pair ID=1,2\nRead-only capture\n' "$HEAD" | sudo tee "$m" >/dev/null
  sudo chmod 0644 "$m"
done
sudo systemctl daemon-reload
sudo systemd-analyze verify rakurs-poller.service rakurs-decoder.service
sudo systemctl enable --now rakurs-poller.service rakurs-decoder.service
sleep 4
systemctl is-active --quiet rakurs-poller.service
systemctl is-active --quiet rakurs-decoder.service
systemctl show rakurs-poller.service rakurs-decoder.service -p ActiveState -p UnitFileState -p IPAddressAllow -p IPAddressDeny
sudo journalctl -u rakurs-poller.service -u rakurs-decoder.service -n 25 --no-pager
success=1
echo "PRODUCTION_CAPTURE_DEPLOY=PASS SHA=$HEAD"
echo "AUTOMATIC_POLLING=OFF; USE WEB CONTROLS TO START"
echo "DECODER_MAPPING_APPROVAL=REQUIRED"
