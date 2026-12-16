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
for start in 9a9a227b79164a056d8980200b7853bf3e050cfc 260671456a0c7c4807f209a2c16f1c7d0f6f3453; do
    INSTALLED=$(git rev-parse "$start:$PREFIX/static/app.js")
    load_plan "$(git rev-parse HEAD)"
    [[ "$BASE" == "$start" && "${NEW_FILES[*]}" == file_import.py ]]
    echo "IMPORT_PLAN_PASS=$start"
done
