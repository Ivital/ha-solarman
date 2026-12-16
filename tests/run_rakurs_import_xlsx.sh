#!/usr/bin/env bash
# Execute the actual installer branch with a simulated service and pip.
set -Eeuo pipefail
umask 077
helper=deploy/rakurs/standalone/ops/prepare_file_import.sh
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
PY=$(command -v python)
runuser(){
    [[ "$1 $2 $3 $4" == '-u rakurs -- '* ]] || return 2
    shift 3
    if [[ ! -e "$tmp/installed" ]]; then return 1; fi
    "$@"
}
cat > "$tmp/python" <<'WRAPPER'
#!/usr/bin/env bash
set -Eeuo pipefail
if [[ "$1 $2 $3" == "-I -m pip" ]]; then
    [[ "$(umask)" == 0022 && "$*" == *"--force-reinstall --no-deps"* ]]
    touch "$TEST_DIR/installed"
    echo pip >> "$TEST_DIR/calls"
else
    exec "$TEST_PYTHON" "$@"
fi
WRAPPER
chmod 700 "$tmp/python"
export TEST_PYTHON="$PY" TEST_DIR="$tmp"
PY="$tmp/python"
for attempt in first retry; do
    source <(sed -n '/^check_import_xlsx(){/,/^echo IMPORT_XLSX_AS_RAKURS=PASS/p' "$helper")
    [[ "$(umask)" == 0077 ]]
    [[ $(cat "$tmp/calls") == pip ]]
done
