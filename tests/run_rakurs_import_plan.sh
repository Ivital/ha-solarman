#!/usr/bin/env bash
set -Eeuo pipefail
helper=deploy/rakurs/standalone/ops/deploy_v166_web_main.sh
source <(sed '/^if \[\[ "\${1:-}" != --root/,$d' "$helper")
gituser(){ command git "$@"; }
git(){
    if [[ "$1" == hash-object && "$3" == /var/www/rakurs-static/app.js ]]; then
        printf '%s\n' "$INSTALLED"
    else
        command git "$@"
    fi
}
if grep -qx 'base=d4e4252b81608c197ef2caa38158be6f5066af82' "$MANIFEST"; then
    load_plan "$(git rev-parse HEAD)"
    [[ "$BASE" == d4e4252b81608c197ef2caa38158be6f5066af82 && ${#NEW_FILES[@]} == 0 ]]
    [[ " ${FILES[*]} " == *" file_import.py "* && " ${FILES[*]} " == *" jsonl_intake.py "* ]]
    echo STORED_IMPORT_UPDATE_PLAN=PASS
    exit 0
fi
for start in 9a9a227b79164a056d8980200b7853bf3e050cfc 260671456a0c7c4807f209a2c16f1c7d0f6f3453; do
    INSTALLED=$(git rev-parse "$start:$PREFIX/static/app.js")
    load_plan "$(git rev-parse HEAD)"
    [[ "$BASE" == "$start" && "${NEW_FILES[*]}" == file_import.py ]]
    [[ " ${FILES[*]} " == *" static/rakurs-v7.js "* ]]
    echo "IMPORT_PLAN_PASS=$start"
done

start=ea15ebb1e8635966c46221d94c5516ec85329a71
INSTALLED=$(git rev-parse "$start:$PREFIX/static/app.js")
load_plan "$(git rev-parse HEAD)"
[[ "$BASE" == "$start" && ${#NEW_FILES[@]} == 0 && ${#FILES[@]} == 2 ]]
echo CHART_ONLY_PLAN=PASS
INSTALLED=unknown
if (load_plan "$(git rev-parse HEAD)"); then exit 1; fi
echo UNKNOWN_BASE_REJECTED=PASS
