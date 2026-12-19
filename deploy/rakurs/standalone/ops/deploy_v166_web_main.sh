#!/usr/bin/env bash
# Web manifest plus exact reviewed monitor and HTTPS-header transitions. No other worker changes.
set -Eeuo pipefail
umask 077
PREFIX=deploy/rakurs/standalone
HELPER=$PREFIX/ops/deploy_v166_web_main.sh
MANIFEST=$PREFIX/ops/web-release.txt
sha_ok(){ [[ "$1" =~ ^[0-9a-f]{40}$ ]]; }

load_plan(){
    local target=$1 entry change expected_blob
    local -a plan changed
    mapfile -t plan < <(gituser show "$target:$MANIFEST")
    [[ "${#plan[@]}" -ge 2 && "${plan[0]}" == base=* ]]
    BASE=${plan[0]#base=}
    sha_ok "$BASE"
    gituser merge-base --is-ancestor "$BASE" "$target"
    FILES=("${plan[@]:1}")
    # A failed import preparation advanced Git but left the live UI intact.
    # Recover the pinned import file list only for the subsequent chart release.
    # All private and public assets must still match the selected base exactly.
    if [[ "$BASE" == ea15ebb1e8635966c46221d94c5516ec85329a71 &&
          "${FILES[*]}" == "static/rakurs-v7.js templates/index.html" ]]; then
        local installed
        installed=$(git hash-object --no-filters /var/www/rakurs-static/app.js)
        case "$installed" in
            c2eb4eb1bfb6de1d804e442631d5053819ccb295|1f53d449de6622ed5f8b6400e20e3b071c029e02)
                mapfile -t plan < <(gituser show "$BASE:$MANIFEST")
                [[ "${plan[0]}" == base=260671456a0c7c4807f209a2c16f1c7d0f6f3453 ]]
                BASE=${plan[0]#base=}
                if [[ "$installed" == c2eb4eb1bfb6de1d804e442631d5053819ccb295 ]]; then
                    BASE=9a9a227b79164a056d8980200b7853bf3e050cfc
                fi
                gituser merge-base --is-ancestor "$BASE" "$target"
                FILES=("${plan[@]:1}" static/rakurs-v7.js) ;;
            01490a204bf5fa2324139313f4be8e7b1befead4) ;;
            *) echo UNKNOWN_IMPORT_BASELINE; exit 1 ;;
        esac
    fi
    MONITOR=0
    INCIDENT_STORE=0
    NEW_FILES=()
    PROXY_FILES=()
    SERVICE_FILES=()
    for entry in "${FILES[@]}"; do
        case "$entry" in
            alerts_events_blueprint.py|archive_modbus_blueprint.py|battery_blueprint.py|core_blueprint.py|domain_blueprints.py|grid_load_blueprint.py|parallel_blueprint.py|weather_pv_blueprint.py)
                # Web-only Python modules. All additions must be regular tracked files.
                if ! gituser cat-file -e "$BASE:$PREFIX/$entry" 2>/dev/null; then
                    [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'A\t'"$PREFIX/$entry" ]]
                    [[ "$(gituser ls-tree "$target" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                    NEW_FILES+=("$entry")
                    continue
                fi ;;
            rakurs-standalone.service)
                # This exact systemd transition is part of the web release.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == 
                    [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
                    for change in "$BASE" "$target"; do
                        [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                    done
                    continue
                fi
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'A\t'"$PREFIX/$entry" ]]
                [[ "$(gituser ls-tree "$target" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                NEW_FILES+=("$entry")
                continue ;;
            app.py|jsonl_intake.py|counter_estimates.py|counter_calendar.py|gen_history.py|common_power_history.py|history_cache.py|daily_report_cache.py|verified_decode.py|energy_integral_audit.py|energy_net_analytics.py|common_load_profile.py|paired_snapshot.py|paired_history.py|archive_integrity.py|battery_planning.py|solar_resource.py|pv_forecast.py|pv_topology_forecast.py|templates/index.html) ;;
            counter_boundary_ledger.py|counter_boundary_reader.py)
                # Existing modules in subsequent releases follow the ordinary
                # exact M/baseline/backup checks. Additions remain pinned.
                if [[ "$BASE" != cb7db9e5e9bbcec006903d4fbe16d16b6d30fb60 ]]; then
                    [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
                    for change in "$BASE" "$target"; do
                        [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                    done
                    continue
                fi
                [[ "$BASE" == cb7db9e5e9bbcec006903d4fbe16d16b6d30fb60 ]]
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'A\t'"$PREFIX/$entry" ]]
                [[ "$(gituser ls-tree "$target" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                NEW_FILES+=("$entry")
                continue ;;
            alert_monitor.py)
                # This one transition has its own timer quiescence, state backup
                # and rollback below. Never accept a different worker by name.
                case "$BASE" in
                    04e4ff81ddc1dfe47369760af015ab0aae2fd178)
                        [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == 00e5f53e8860bf33ae916e70d323b1319b5cc075 ]]
                        [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == c60929651439bda6a2ab5d6f292c66ad213719d0 ]] ;;
                    e48fc0bfac488d861bb94abdc8a8f5884070cb35)
                        [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == c60929651439bda6a2ab5d6f292c66ad213719d0 ]]
                        [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == de62dc8e4e3b617aac27a7ea858df0e666f6911c ]]
                        INCIDENT_STORE=1 ;;
                    *) echo UNSUPPORTED_MONITOR_TRANSITION; exit 1 ;;
                esac
                MONITOR=1 ;;
            static/*)
                [[ "$entry" =~ ^static/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(js|css)$ ]] ;;
            *) echo "UNSUPPORTED_WEB_FILE=$entry"; exit 1 ;;
        esac
        # Existing regular source files only, not additions, removals or renames.
        [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
        for change in "$BASE" "$target"; do
            [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
        done
    done
    [[ "$(printf '%s\n' "${FILES[@]}" | sort -u | wc -l)" -eq "${#FILES[@]}" ]]
    mapfile -t changed < <(gituser diff --name-only "$BASE" "$target")
    for entry in "${changed[@]}"; do
        case "$entry" in
            .github/workflows/rakurs-release-gate.yml)
                # Reviewed frontend browser CI transition; repository-only,
                # never installed into WEB/PUBLIC. Keep this exception exact.
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$BASE:$(gituser rev-parse "$target:$entry")" in
                    6b83f16aeade2622bc4f45469a16a0a9bf071e8e:7f8fd09b05d0f7709cf9faffe7bacc75deca08d0|92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e:09ae90c9d0292567ab828baaf418c1853d588b1b|92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e:8fb6d951704be58f83904de8b2221003e447cd97) ;;
                    *) echo "OUT_OF_SCOPE=$entry"; exit 1 ;;
                esac
                echo "CI_ONLY_NOT_DEPLOYED=$entry"
                continue ;;
            tools/ci_changed.py)
                # Reviewed CI-only transition: repository checkout only, never
                # part of FILES or copied to WEB/PUBLIC. Pin the exact blob.
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$(gituser rev-parse "$target:$entry")" in
                    1b912325c08bd0265d5f85b1e438884247da32cb|f6bfd155c301cbff502f89ab568aadd79f04c0c5) ;;
                    *) echo "OUT_OF_SCOPE=$entry"; exit 1 ;;
                esac
                echo "CI_ONLY_NOT_DEPLOYED=$entry"
                continue ;;
            "$PREFIX/historical_bulk.py"|"$PREFIX/historical_replay.py")
                # These are offline archive repair entrypoints, not installed
                # service modules. Execute from the exact reviewed checkout.
                # Permit only the pinned C062 transition, not arbitrary changes.
                [[ "$BASE" == 17c601602f0fde515418f576c146ffdc7bee79b4 ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$entry" in
                    "$PREFIX/historical_bulk.py") expected_blob=7dd3a2864d18b7b93bd607a3a1da8be64c954da1 ;;
                    "$PREFIX/historical_replay.py") expected_blob=f410da6b0be719f1f65756c4a28601c54c51db0f ;;
                esac
                [[ "$(gituser rev-parse "$target:$entry")" == "$expected_blob" ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                echo "OFFLINE_TOOL_NOT_DEPLOYED=$entry"
                continue ;;
            rakurs-standalone.service)
                # Pin the exact service transition represented in this release.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
                for change in "$BASE" "$target"; do
                    [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                done
                [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == f2a924654fc0e3027d3af8610536b165066b10d5 ]]
                [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == 217a6e95113845df71514b7f743d712c06926f54 ]]
                SERVICE_FILES+=("$entry")
                continue ;;
            "$PREFIX/nginx-standalone.conf"|"$PREFIX/nginx-standalone-static.conf")
                # Exact HSTS-only template transition. Select the installed vhost
                # by its baseline bytes before touching it; never install two vhosts.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$entry" in
                    "$PREFIX/nginx-standalone.conf")
                        [[ "$(gituser rev-parse "$BASE:$entry")" == 082f4f6d858030fd0aaa93e729624d3b56fefd66 ]]
                        expected_blob=187ef468ebae4da8f1b52456c87b522a29437eab ;;
                    "$PREFIX/nginx-standalone-static.conf")
                        [[ "$(gituser rev-parse "$BASE:$entry")" == 4e80b83607d9a6807742238b64be26dddabb4d37 ]]
                        expected_blob=bca7f0e846747559989df308c23acf50f7bb74b4 ;;
                esac
                [[ "$(gituser rev-parse "$target:$entry")" == "$expected_blob" ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                PROXY_FILES+=("${entry#"$PREFIX/"}")
                continue ;;
            "$PREFIX/rakurs-standalone.service")
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$entry")" == $'M\t'"$entry" ]]
                [[ "$(gituser rev-parse "$target:$entry")" == 217a6e95113845df71514b7f743d712c06926f54 ]]
                printf '%s\n' "${FILES[@]}" | grep -Fxq "rakurs-standalone.service" || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                echo SYSTEMD_UNIT_DEPLOYED=rakurs-standalone.service
                continue ;;
            "$PREFIX/audit_unified_mysql_readonly.sh"|"$PREFIX/deploy_parallel_ui.sh"|"$PREFIX/ops/runtime-layout.json"|"$PREFIX/parallel_release_manifest.txt")
                # These reviewed inventory and installer changes are repository-only.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$entry" in
                    "$PREFIX/audit_unified_mysql_readonly.sh") expected_blob=b332af883ec5cf4deacd9c70c0316512a3f71a08 ;;
                    "$PREFIX/deploy_parallel_ui.sh") expected_blob=65330df43bd6f2b378567d345bd79b401f22bc26 ;;
                    "$PREFIX/ops/runtime-layout.json") expected_blob=58252e3158698cd5346c7d5d6c5be9102b101aab ;;
                    "$PREFIX/parallel_release_manifest.txt") expected_blob=dc2d1b36618fd4258d7dbb31b8b5e0cd03e51016 ;;
                esac
                [[ "$(gituser rev-parse "$target:$entry")" == "$expected_blob" ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                echo "REPO_ONLY_NOT_DEPLOYED=$entry"
                continue ;;
            "$PREFIX/ops/prepare_file_import.sh"|"$PREFIX/release_manifest.txt"|"$PREFIX/import_schema.sql"|"$PREFIX/requirements.txt"|docs/*|tests/*|"$HELPER"|"$MANIFEST"|"${PREFIX}/ops/accept_v173_wide_cycle.py"|"$PREFIX/ops/README.md"|"$PREFIX/ops/commission_c062_identity.py"|"$PREFIX/verified_decode_schema.sql"|"$PREFIX/install_pv_timer.sh"|"$PREFIX/rakurs-pv-refresh.service") continue ;;
        esac
        [[ "$entry" == "$PREFIX/"* ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
        printf '%s\n' "${FILES[@]}" | grep -Fxq "${entry#"$PREFIX/"}" || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
    done
    [[ ${#PROXY_FILES[@]} == 0 || ${#PROXY_FILES[@]} == 2 ]]
    [[ ${#SERVICE_FILES[@]} == 0 || ${#SERVICE_FILES[@]} == 1 ]]
    # All three app aliases must be updated together.
    local a count=0
    for a in app-parallel-twin-20261125.js app.js app-stable-20261124.js; do
        if printf '%s\n' "${FILES[@]}" | grep -Fxq "static/$a"; then count=$((count+1)); fi
    done
    [[ "$count" == 0 || "$count" == 3 ]]
}

# Read-only preflight for the exact Git manifest; no sudo, services or MySQL.
if [[ "${1:-}" == --check-plan ]]; then
    [[ $# == 2 ]]
    EXPECTED=$2
    sha_ok "$EXPECTED"
    REPO=$(git rev-parse --show-toplevel)
    gituser(){ git -C "$REPO" "$@"; }
    load_plan "$EXPECTED"
    printf 'WEB_FILE=%s\n' "${FILES[@]}"
    if (("${#NEW_FILES[@]}")); then printf 'NEW_WEB_FILE=%s\n' "${NEW_FILES[@]}"; fi
    if (("${#PROXY_FILES[@]}")); then printf 'PROXY_TEMPLATE=%s\n' "${PROXY_FILES[@]}"; fi
    if (("${#SERVICE_FILES[@]}")); then printf 'SYSTEMD_UNIT=%s\n' "${SERVICE_FILES[@]}"; fi
    echo WEB_RELEASE_PLAN=PASS
    exit 0
fi

if [[ "${1:-}" != --root ]]; then
    EXPECTED=${1:?Expected green main SHA}
    RELEASE_RUN=${2:?Release gate run ID}
    INFRA_RUN=${3:?Infrastructure run ID}
    [[ $# == 3 && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
    sha_ok "$EXPECTED"
    cd /home/ivital/deye-monitoring-src
    REPO=$PWD OPERATOR=$(id -un)
    REPORT="$HOME/RAKURS-V166-WEB-$(date +%Y%m%d-%H%M%S).log"
    TEMP=$(mktemp)
    exec > >(tee -a "$REPORT") 2>&1
    trap 'rc=$?; rm -f -- "$TEMP"; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
    gituser(){ git -C "$REPO" "$@"; }
    git fetch origin main
    test "$(git rev-parse origin/main)" = "$EXPECTED"
    test "$(git branch --show-current)" = main
    test -z "$(git status --porcelain)"
    load_plan "$EXPECTED"
    case "$(git rev-parse HEAD)" in
        "$BASE"|"$EXPECTED") ;;
        260671456a0c7c4807f209a2c16f1c7d0f6f3453)
            [[ "$BASE" == 9a9a227b79164a056d8980200b7853bf3e050cfc && " ${NEW_FILES[*]} " == *" file_import.py "* ]] ;;
        ea15ebb1e8635966c46221d94c5516ec85329a71|a49005bd10e868a9946eeec56c3d95368f7cd5ca|5b2d322152d923cac6d6cee482e22693b1f4b9dd)
            [[ " ${NEW_FILES[*]} " == *" file_import.py "* || "$BASE" == ea15ebb1e8635966c46221d94c5516ec85329a71 ]]
            git merge-base --is-ancestor HEAD "$EXPECTED" ;;
        *)
            gituser merge-base --is-ancestor "$BASE" HEAD &&
                gituser merge-base --is-ancestor HEAD "$EXPECTED" || { echo UNEXPECTED_LOCAL_HEAD; exit 1; } ;;
    esac
    for RUN in "$RELEASE_RUN" "$INFRA_RUN"; do
        if [[ "$RUN" == "$RELEASE_RUN" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
        META=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status --jq '[.workflowName,.headSha,.headBranch,.event,.status]|join("|")')
        [[ "$META" == "$NAME|$EXPECTED|main|push|"* ]]
        if [[ "$META" != *"|completed" ]]; then timeout 1200 gh run watch "$RUN" --repo Ivital/ha-solarman --exit-status; fi
        RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        echo "$RUN: $RESULT"
        test "$RESULT" = "$NAME|$EXPECTED|main|push|completed|success"
    done
    echo CI_GATE=PASS
    git show "$EXPECTED:$HELPER" > "$TEMP"
    bash -n "$TEMP"
    sudo -v
    git merge --ff-only "$EXPECTED"
    sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$REPO" "$OPERATOR" "$EXPECTED" < "$TEMP"
    exit
fi

[[ $EUID == 0 && $# == 4 ]]
REPO=$2 OPERATOR=$3 EXPECTED=$4
sha_ok "$EXPECTED"
WEB=/opt/rakurs/standalone PUBLIC=/var/www/rakurs-static
VHOST=/etc/nginx/sites-available/rakurs-https.conf
DOMAIN=rakurs.zakryttya.org.ua UNIT=rakurs-standalone.service
SYSTEMD_UNIT=/etc/systemd/system/rakurs-standalone.service
UNITS=(rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test "$(gituser branch --show-current)" = main
load_plan "$EXPECTED"
# PV modules are also used by the opt-in forecast worker.
for f in "${FILES[@]}"; do
    case "$f" in
        pv_forecast.py|pv_topology_forecast.py)
            for service in rakurs-pv-hourly.timer rakurs-pv-refresh.service; do
                state=$(systemctl show "$service" -p ActiveState --value)
                [[ "$state" == inactive ]] || { echo "STOP_PV_WORKER_STATE=$service:$state"; exit 1; }
            done
            echo PV_WORKERS_INACTIVE=PASS
            break ;;
    esac
done
WORK=$(mktemp -d)
BACKUP=
ARMED=0
TIMER_PAUSED=0
ALERT_TIMER=rakurs-alert-monitor.timer
ALERT_UNIT=rakurs-alert-monitor.service
ALERT_STATE=/var/lib/rakurs-alerts/state.json
ALERT_JOURNAL=/var/lib/rakurs-alerts/incidents.sqlite3
wait_alert_idle(){
    local state
    for i in {1..60}; do
        state=$(systemctl show "$ALERT_UNIT" -p ActiveState --value) || return 1
        if [[ $state == inactive ]]; then return 0; fi
        if [[ $state != activating && $state != active && $state != deactivating ]]; then return 1; fi
        sleep 1
    done
    return 1
}
restore_monitor(){
    [[ $MONITOR == 1 ]] || return 0
    local tmp
    systemctl stop "$ALERT_TIMER" || return 1
    if [[ "$(systemctl show "$ALERT_UNIT" -p ActiveState --value)" != failed ]]; then
        wait_alert_idle || return 1
    fi
    if [[ $INCIDENT_STORE == 1 ]]; then
        # First migration only. Preserve any new journal for recovery, never discard it.
        local suffix
        for suffix in "" -journal -wal -shm; do
            if [[ -e "$ALERT_JOURNAL$suffix" || -L "$ALERT_JOURNAL$suffix" ]]; then
                mv -- "$ALERT_JOURNAL$suffix" "$BACKUP/incidents.sqlite3$suffix" || return 1
            fi
        done
    fi
    tmp=$(mktemp /var/lib/rakurs-alerts/.restore.XXXXXXXX) || return 1
    cp -p "$BACKUP/alert-state.json" "$tmp" && mv -fT "$tmp" "$ALERT_STATE"
}
PATHS=() ASSETS=()
declare -A SOURCE INODE LINK_COUNT GROUP_FIRST
identity(){
    # Reloading Nginx is allowed only for the pinned HSTS transition. Check
    # its master PID and start timestamp, and keep all other identities exact.
    if (("${#PROXY_FILES[@]}")); then
        systemctl show rakurs-poller.service rakurs-decoder.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic
        systemctl show nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic
    else
        systemctl show "${UNITS[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic
    fi
}
https(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS "$@"; }
http_status(){ https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    for i in {1..15}; do
        if systemctl is-active --quiet "$UNIT" && [[ "$(http_status || true)" == "$HTTP_BASE" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
verify_http(){
    local version=$1 f
    for f in "${ASSETS[@]}"; do
        https -f "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$WORK/$version/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
verify_hsts(){
    local path status
    for path in /login /api/v1/status /static/rakurs-v7.js; do
        status=$(https -D "$WORK/hsts.headers" -o /dev/null -w '%{http_code}' "https://$DOMAIN$path") || return 1
        case "$path:$status" in
            /login:200|/api/v1/status:303|/api/v1/status:401|/static/rakurs-v7.js:200) ;;
            *) echo "HSTS_UNEXPECTED_STATUS=$path:$status"; return 1 ;;
        esac
        tr -d '\r' < "$WORK/hsts.headers" | grep -Fxi 'Strict-Transport-Security: max-age=31536000' >/dev/null || return 1
        echo "HSTS_MATCH=$path"
    done
}
verify_installed(){
    local version=$1 dst key actual f
    for f in "${NEW_FILES[@]}"; do
        if [[ "$version" == base ]]; then
            [[ ! -e "$WEB/$f" && ! -L "$WEB/$f" ]] || return 1
        else
            [[ -f "$WEB/$f" && ! -L "$WEB/$f" && "$(stat -c %h "$WEB/$f")" == 1 ]] || return 1
            cmp "$WORK/new/$f" "$WEB/$f" || return 1
        fi
    done
    local -A seen=() groups=()
    for dst in "${PATHS[@]}"; do
        cmp "$WORK/$version/${SOURCE[$dst]}" "/$dst" || return 1
        [[ ! -L "/$dst" ]] || return 1
        key=${INODE[$dst]}
        actual=$(stat -c '%d:%i' "/$dst") || return 1
        if [[ -v groups[$key] ]]; then [[ "${groups[$key]}" == "$actual" ]] || return 1; else groups[$key]=$actual; fi
        if [[ -v seen[$actual] ]]; then [[ "${seen[$actual]}" == "$key" ]] || return 1; else seen[$actual]=$key; fi
        [[ "$(stat -c %h "/$dst")" == "${LINK_COUNT[$key]}" ]] || return 1
    done
}
restore(){
    local monitor_rc=0 f
    restore_monitor || monitor_rc=1
    systemctl stop "$UNIT" || return 1
    for f in "${NEW_FILES[@]}"; do rm -f -- "$WEB/$f" || return 1; done
    rm -f -- "${PATHS[@]/#//}" &&
        tar -xpf "$BACKUP/files.tar" -C / &&
        verify_installed base || return 1
    if (("${#SERVICE_FILES[@]}")); then systemctl daemon-reload || return 1; fi
    if (("${#PROXY_FILES[@]}")); then
        nginx -t && systemctl reload nginx || return 1
    fi
    systemctl start "$UNIT" && ready && verify_http base && [[ $monitor_rc == 0 ]]
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    if [[ "$TIMER_PAUSED" == 1 ]]; then
        if systemctl start "$ALERT_TIMER" && systemctl is-active --quiet "$ALERT_TIMER"; then
            echo MONITOR_TIMER_RESTORED=YES
        else echo MONITOR_TIMER_RESTORE_FAILED; rc=1; fi
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM

for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    if [[ " ${NEW_FILES[*]} " == *" $f "* || "$BASE" == cb7db9e5e9bbcec006903d4fbe16d16b6d30fb60 && ( "$f" == counter_boundary_ledger.py || "$f" == counter_boundary_reader.py ) ]]; then
        [[ ! -e "$WEB/$f" && ! -L "$WEB/$f" ]]
        /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f"
        continue
    fi
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    if [[ "$f" == rakurs-standalone.service ]]; then
        dst="${SYSTEMD_UNIT#/}"; PATHS+=("$dst"); SOURCE[$dst]=$f
    else
        dst="${WEB#/}/$f"; PATHS+=("$dst"); SOURCE[$dst]=$f
    fi
    case "$f" in
        static/*)
            name=${f#static/}
            dst="${PUBLIC#/}/$name"; PATHS+=("$dst"); SOURCE[$dst]=$f
            ASSETS+=("$name")
            if [[ "$f" == *.js ]]; then node --check "$WORK/new/$f"; fi ;;
        *.py)
            /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f" ;;
        *.service)
            systemd-analyze verify "$WORK/new/$f" ;;
    esac
done
if (("${#PROXY_FILES[@]}")); then
    [[ -f "$VHOST" && ! -L "$VHOST" && "$(realpath "$VHOST")" == "$VHOST" ]]
    proxy_match=
    for f in "${PROXY_FILES[@]}"; do
        gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
        gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
        if cmp -s "$WORK/base/$f" "$VHOST"; then
            [[ -z "$proxy_match" ]]
            proxy_match=$f
        fi
    done
    [[ -n "$proxy_match" ]] || { echo UNRECOGNIZED_NGINX_BASELINE; exit 1; }
    nginx -t
    dst="${VHOST#/}"; PATHS+=("$dst"); SOURCE[$dst]=$proxy_match
    echo "PROXY_BASELINE_TEMPLATE=$proxy_match"
fi
for dst in "${PATHS[@]}"; do
    [[ -f "/$dst" && ! -L "/$dst" && "$(realpath "/$dst")" == "/$dst" ]] || { echo "INVALID_BASELINE_PATH=/$dst"; exit 1; }
    cmp "$WORK/base/${SOURCE[$dst]}" "/$dst"
    key=$(stat -c '%d:%i' "/$dst")
    INODE[$dst]=$key
    LINK_COUNT[$key]=$(( ${LINK_COUNT[$key]:-0} + 1 ))
    if [[ -v GROUP_FIRST[$key] ]]; then
        cmp "$WORK/new/${SOURCE[$dst]}" "$WORK/new/${SOURCE[${GROUP_FIRST[$key]}]}"
    else GROUP_FIRST[$key]=$dst; fi
done
# Reject any link to a file outside the exact manifest, rather than break it.
verify_installed base
for f in "${ASSETS[@]}"; do
    if [[ "$f" == app.js || "$f" == app-stable-20261124.js ]]; then cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"; fi
done
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
BEFORE=$(identity)
HTTP_BASE=$(http_status)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
verify_http base
BACKUP=$(mktemp -d /var/backups/rakurs-web.XXXXXXXX)
tar -cpf "$BACKUP/files.tar" -C / "${PATHS[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
echo BASELINE=PASS
if [[ " ${NEW_FILES[*]} " == *" file_import.py "* ]]; then
    gituser show "$EXPECTED:$PREFIX/ops/prepare_file_import.sh" > "$WORK/prepare_file_import.sh"
    bash "$WORK/prepare_file_import.sh"
fi
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.deploy.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
relink(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.alias.XXXXXXXX")
    rm "$tmp"; ln "$src" "$tmp"; mv -fT "$tmp" "$dst"
}
if [[ $MONITOR == 1 ]]; then
    systemctl is-active --quiet "$ALERT_TIMER"
    [[ "$(systemctl show "$ALERT_UNIT" -p User --value)" == rakurs ]]
    [[ "$(systemctl show "$ALERT_UNIT" -p ExecStart --value)" == *"standalone.alert_monitor"* ]]
    TIMER_PAUSED=1
    systemctl stop "$ALERT_TIMER"
    wait_alert_idle
    [[ -s "$ALERT_STATE" && ! -L "$ALERT_STATE" && "$(realpath "$ALERT_STATE")" == "$ALERT_STATE" ]]
    cp -p "$ALERT_STATE" "$BACKUP/alert-state.json"
    cmp "$BACKUP/alert-state.json" "$ALERT_STATE"
    if [[ $INCIDENT_STORE == 1 ]]; then
        for suffix in "" -journal -wal -shm; do
            [[ ! -e "$ALERT_JOURNAL$suffix" && ! -L "$ALERT_JOURNAL$suffix" ]] || { echo INCIDENT_STORE_ALREADY_EXISTS; exit 1; }
        done
    fi
    echo MONITOR_BACKUP=PASS
fi
ARMED=1
systemctl stop "$UNIT"
for f in "${NEW_FILES[@]}"; do
    [[ ! -e "$WEB/$f" && ! -L "$WEB/$f" ]]
    install -o "$(stat -c %u "$WEB/app.py")" -g "$(stat -c %g "$WEB/app.py")" -m "$(stat -c %a "$WEB/app.py")" "$WORK/new/$f" "$WEB/$f"
done
for dst in "${PATHS[@]}"; do
    first=${GROUP_FIRST[${INODE[$dst]}]}
    if [[ "$dst" == "$first" ]]; then replace "$WORK/new/${SOURCE[$dst]}" "/$dst"
    else relink "/$first" "/$dst"; fi
done
verify_installed new
echo ALIASES_PRESERVED=PASS
if (("${#PROXY_FILES[@]}")); then nginx -t; fi
if (("${#SERVICE_FILES[@]}")); then
    systemctl daemon-reload
    echo SYSTEMD_DAEMON_RELOAD=PASS
fi
systemctl start "$UNIT"
ready
if (("${#SERVICE_FILES[@]}")); then
    [[ -d /run/rakurs-standalone && ! -L /run/rakurs-standalone ]]
    [[ "$(stat -c '%U:%G:%a' /run/rakurs-standalone)" == rakurs:rakurs:750 ]]
    echo RUNTIME_DIRECTORY=PASS
fi
if (("${#PROXY_FILES[@]}")); then
    systemctl reload nginx
    ready
    verify_hsts
fi
verify_http new
if [[ $MONITOR == 1 ]]; then
    systemctl start "$ALERT_UNIT"
    wait_alert_idle
    runuser -u rakurs -- /var/lib/rakurs/.venv/bin/python -I -B - "$ALERT_STATE" <<'CHECK_MONITOR'
from datetime import datetime, timezone
import json, sys
with open(sys.argv[1]) as f:
    state=json.load(f)
age=(datetime.now(timezone.utc)-datetime.fromisoformat(state["checked_at_utc"])).total_seconds()
pipeline=state["pipeline"]
if not (0<=age<=120 and pipeline["failed_probes"]==[] and
        [s["slot"] for s in pipeline["slots"]]==[1,2] and
        state["telemetry_quality"]["state"]=="available" and
        all(state["rules"][k]["phase"]=="normal" for k in ("mysql","configuration","diagnostics"))):
    raise SystemExit("MONITOR_CHECK_FAILED")
print("MONITOR_CHECK=PASS")
CHECK_MONITOR
    if [[ $INCIDENT_STORE == 1 ]]; then
        [[ -f "$ALERT_JOURNAL" && ! -L "$ALERT_JOURNAL" && "$(stat -c '%U:%a' "$ALERT_JOURNAL")" == rakurs:600 ]]
        /var/lib/rakurs/.venv/bin/python -I -B - "$ALERT_JOURNAL" "$ALERT_STATE" "$BACKUP/alert-state.json" <<'CHECK_INCIDENTS'
import json, sqlite3, sys
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone
def normalize(item):
    result={k:item.get(k) for k in ("key","label","kind","at","start","reason")}
    for key in ("at","start"):
        if result[key] is not None:
            result[key]=datetime.fromisoformat(result[key]).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
    return json.dumps(result,ensure_ascii=False,sort_keys=True)
with closing(sqlite3.connect(Path(sys.argv[1]).as_uri()+"?mode=ro",uri=True)) as db:
    assert db.execute("PRAGMA quick_check").fetchone()==("ok",)
    canonical=json.loads(db.execute("SELECT payload FROM monitor_state WHERE id=1").fetchone()[0])
    events={normalize(json.loads(row[0])) for row in db.execute("SELECT payload FROM incidents")}
legacy=json.loads(Path(sys.argv[2]).read_text())
seed=json.loads(Path(sys.argv[3]).read_text())
assert canonical==legacy
assert {normalize(e) for e in seed["events"]+canonical["events"]}<=events
print("INCIDENT_MIGRATION=PASS", "legacy_events="+str(len(seed["events"])), "stored_events="+str(len(events)))
CHECK_INCIDENTS
    fi
fi
test "$BEFORE" = "$(identity)"
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
if [[ $MONITOR == 1 ]]; then
    systemctl start "$ALERT_TIMER"
    systemctl is-active --quiet "$ALERT_TIMER"
fi
ARMED=0
TIMER_PAUSED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
if (("${#PROXY_FILES[@]}")); then
    echo POLLER_DECODER_UNCHANGED=PASS
    echo NGINX_HSTS_RELOAD=PASS
else
    echo POLLER_DECODER_NGINX_UNCHANGED=PASS
fi
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo V166_WEB_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
M\t'"$PREFIX/$entry" ]]
                for change in "$BASE" "$target"; do
                    [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                done
                [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == f2a924654fc0e3027d3af8610536b165066b10d5 ]]
                [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == 217a6e95113845df71514b7f743d712c06926f54 ]]
                continue ;;
            file_import.py)
                if gituser cat-file -e "$BASE:$PREFIX/$entry" 2>/dev/null; then
                    [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
                    for change in "$BASE" "$target"; do
                        [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                    done
                    continue
                fi
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'A\t'"$PREFIX/$entry" ]]
                [[ "$(gituser ls-tree "$target" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                NEW_FILES+=("$entry")
                continue ;;
            app.py|jsonl_intake.py|counter_estimates.py|counter_calendar.py|gen_history.py|common_power_history.py|history_cache.py|daily_report_cache.py|verified_decode.py|energy_integral_audit.py|energy_net_analytics.py|common_load_profile.py|paired_snapshot.py|paired_history.py|archive_integrity.py|battery_planning.py|solar_resource.py|pv_forecast.py|pv_topology_forecast.py|templates/index.html) ;;
            counter_boundary_ledger.py|counter_boundary_reader.py)
                # Existing modules in subsequent releases follow the ordinary
                # exact M/baseline/backup checks. Additions remain pinned.
                if [[ "$BASE" != cb7db9e5e9bbcec006903d4fbe16d16b6d30fb60 ]]; then
                    [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
                    for change in "$BASE" "$target"; do
                        [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                    done
                    continue
                fi
                [[ "$BASE" == cb7db9e5e9bbcec006903d4fbe16d16b6d30fb60 ]]
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'A\t'"$PREFIX/$entry" ]]
                [[ "$(gituser ls-tree "$target" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                NEW_FILES+=("$entry")
                continue ;;
            alert_monitor.py)
                # This one transition has its own timer quiescence, state backup
                # and rollback below. Never accept a different worker by name.
                case "$BASE" in
                    04e4ff81ddc1dfe47369760af015ab0aae2fd178)
                        [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == 00e5f53e8860bf33ae916e70d323b1319b5cc075 ]]
                        [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == c60929651439bda6a2ab5d6f292c66ad213719d0 ]] ;;
                    e48fc0bfac488d861bb94abdc8a8f5884070cb35)
                        [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == c60929651439bda6a2ab5d6f292c66ad213719d0 ]]
                        [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == de62dc8e4e3b617aac27a7ea858df0e666f6911c ]]
                        INCIDENT_STORE=1 ;;
                    *) echo UNSUPPORTED_MONITOR_TRANSITION; exit 1 ;;
                esac
                MONITOR=1 ;;
            static/*)
                [[ "$entry" =~ ^static/[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(js|css)$ ]] ;;
            *) echo "UNSUPPORTED_WEB_FILE=$entry"; exit 1 ;;
        esac
        # Existing regular source files only, not additions, removals or renames.
        [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
        for change in "$BASE" "$target"; do
            [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
        done
    done
    [[ "$(printf '%s\n' "${FILES[@]}" | sort -u | wc -l)" -eq "${#FILES[@]}" ]]
    mapfile -t changed < <(gituser diff --name-only "$BASE" "$target")
    for entry in "${changed[@]}"; do
        case "$entry" in
            .github/workflows/rakurs-release-gate.yml)
                # Reviewed frontend browser CI transition; repository-only,
                # never installed into WEB/PUBLIC. Keep this exception exact.
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$BASE:$(gituser rev-parse "$target:$entry")" in
                    6b83f16aeade2622bc4f45469a16a0a9bf071e8e:7f8fd09b05d0f7709cf9faffe7bacc75deca08d0|92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e:09ae90c9d0292567ab828baaf418c1853d588b1b|92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e:8fb6d951704be58f83904de8b2221003e447cd97) ;;
                    *) echo "OUT_OF_SCOPE=$entry"; exit 1 ;;
                esac
                echo "CI_ONLY_NOT_DEPLOYED=$entry"
                continue ;;
            tools/ci_changed.py)
                # Reviewed CI-only transition: repository checkout only, never
                # part of FILES or copied to WEB/PUBLIC. Pin the exact blob.
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$(gituser rev-parse "$target:$entry")" in
                    1b912325c08bd0265d5f85b1e438884247da32cb|f6bfd155c301cbff502f89ab568aadd79f04c0c5) ;;
                    *) echo "OUT_OF_SCOPE=$entry"; exit 1 ;;
                esac
                echo "CI_ONLY_NOT_DEPLOYED=$entry"
                continue ;;
            "$PREFIX/historical_bulk.py"|"$PREFIX/historical_replay.py")
                # These are offline archive repair entrypoints, not installed
                # service modules. Execute from the exact reviewed checkout.
                # Permit only the pinned C062 transition, not arbitrary changes.
                [[ "$BASE" == 17c601602f0fde515418f576c146ffdc7bee79b4 ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$entry" in
                    "$PREFIX/historical_bulk.py") expected_blob=7dd3a2864d18b7b93bd607a3a1da8be64c954da1 ;;
                    "$PREFIX/historical_replay.py") expected_blob=f410da6b0be719f1f65756c4a28601c54c51db0f ;;
                esac
                [[ "$(gituser rev-parse "$target:$entry")" == "$expected_blob" ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                echo "OFFLINE_TOOL_NOT_DEPLOYED=$entry"
                continue ;;
            rakurs-standalone.service)
                # Pin the exact service transition represented in this release.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$PREFIX/$entry")" == $'M\t'"$PREFIX/$entry" ]]
                for change in "$BASE" "$target"; do
                    [[ "$(gituser ls-tree "$change" -- "$PREFIX/$entry" | cut -d' ' -f1)" == 100644 ]]
                done
                [[ "$(gituser rev-parse "$BASE:$PREFIX/$entry")" == f2a924654fc0e3027d3af8610536b165066b10d5 ]]
                [[ "$(gituser rev-parse "$target:$PREFIX/$entry")" == 217a6e95113845df71514b7f743d712c06926f54 ]]
                SERVICE_FILES+=("$entry")
                continue ;;
            "$PREFIX/nginx-standalone.conf"|"$PREFIX/nginx-standalone-static.conf")
                # Exact HSTS-only template transition. Select the installed vhost
                # by its baseline bytes before touching it; never install two vhosts.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$entry" in
                    "$PREFIX/nginx-standalone.conf")
                        [[ "$(gituser rev-parse "$BASE:$entry")" == 082f4f6d858030fd0aaa93e729624d3b56fefd66 ]]
                        expected_blob=187ef468ebae4da8f1b52456c87b522a29437eab ;;
                    "$PREFIX/nginx-standalone-static.conf")
                        [[ "$(gituser rev-parse "$BASE:$entry")" == 4e80b83607d9a6807742238b64be26dddabb4d37 ]]
                        expected_blob=bca7f0e846747559989df308c23acf50f7bb74b4 ;;
                esac
                [[ "$(gituser rev-parse "$target:$entry")" == "$expected_blob" ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                PROXY_FILES+=("${entry#"$PREFIX/"}")
                continue ;;
            "$PREFIX/rakurs-standalone.service")
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser diff --name-status "$BASE" "$target" -- "$entry")" == $'M\t'"$entry" ]]
                [[ "$(gituser rev-parse "$target:$entry")" == 217a6e95113845df71514b7f743d712c06926f54 ]]
                printf '%s\n' "${FILES[@]}" | grep -Fxq "rakurs-standalone.service" || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                echo SYSTEMD_UNIT_DEPLOYED=rakurs-standalone.service
                continue ;;
            "$PREFIX/audit_unified_mysql_readonly.sh"|"$PREFIX/deploy_parallel_ui.sh"|"$PREFIX/ops/runtime-layout.json"|"$PREFIX/parallel_release_manifest.txt")
                # These reviewed inventory and installer changes are repository-only.
                [[ "$BASE" == 92c810a3cccee920aa2fcc91b0b5f4099cfcbd9e ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                [[ "$(gituser ls-tree "$target" -- "$entry" | cut -d' ' -f1)" == 100644 ]]
                case "$entry" in
                    "$PREFIX/audit_unified_mysql_readonly.sh") expected_blob=b332af883ec5cf4deacd9c70c0316512a3f71a08 ;;
                    "$PREFIX/deploy_parallel_ui.sh") expected_blob=65330df43bd6f2b378567d345bd79b401f22bc26 ;;
                    "$PREFIX/ops/runtime-layout.json") expected_blob=58252e3158698cd5346c7d5d6c5be9102b101aab ;;
                    "$PREFIX/parallel_release_manifest.txt") expected_blob=dc2d1b36618fd4258d7dbb31b8b5e0cd03e51016 ;;
                esac
                [[ "$(gituser rev-parse "$target:$entry")" == "$expected_blob" ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
                echo "REPO_ONLY_NOT_DEPLOYED=$entry"
                continue ;;
            "$PREFIX/ops/prepare_file_import.sh"|"$PREFIX/release_manifest.txt"|"$PREFIX/import_schema.sql"|"$PREFIX/requirements.txt"|docs/*|tests/*|"$HELPER"|"$MANIFEST"|"${PREFIX}/ops/accept_v173_wide_cycle.py"|"$PREFIX/ops/README.md"|"$PREFIX/ops/commission_c062_identity.py"|"$PREFIX/verified_decode_schema.sql"|"$PREFIX/install_pv_timer.sh"|"$PREFIX/rakurs-pv-refresh.service") continue ;;
        esac
        [[ "$entry" == "$PREFIX/"* ]] || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
        printf '%s\n' "${FILES[@]}" | grep -Fxq "${entry#"$PREFIX/"}" || { echo "OUT_OF_SCOPE=$entry"; exit 1; }
    done
    [[ ${#PROXY_FILES[@]} == 0 || ${#PROXY_FILES[@]} == 2 ]]
    [[ ${#SERVICE_FILES[@]} == 0 || ${#SERVICE_FILES[@]} == 1 ]]
    # All three app aliases must be updated together.
    local a count=0
    for a in app-parallel-twin-20261125.js app.js app-stable-20261124.js; do
        if printf '%s\n' "${FILES[@]}" | grep -Fxq "static/$a"; then count=$((count+1)); fi
    done
    [[ "$count" == 0 || "$count" == 3 ]]
}

# Read-only preflight for the exact Git manifest; no sudo, services or MySQL.
if [[ "${1:-}" == --check-plan ]]; then
    [[ $# == 2 ]]
    EXPECTED=$2
    sha_ok "$EXPECTED"
    REPO=$(git rev-parse --show-toplevel)
    gituser(){ git -C "$REPO" "$@"; }
    load_plan "$EXPECTED"
    printf 'WEB_FILE=%s\n' "${FILES[@]}"
    if (("${#NEW_FILES[@]}")); then printf 'NEW_WEB_FILE=%s\n' "${NEW_FILES[@]}"; fi
    if (("${#PROXY_FILES[@]}")); then printf 'PROXY_TEMPLATE=%s\n' "${PROXY_FILES[@]}"; fi
    if (("${#SERVICE_FILES[@]}")); then printf 'SYSTEMD_UNIT=%s\n' "${SERVICE_FILES[@]}"; fi
    echo WEB_RELEASE_PLAN=PASS
    exit 0
fi

if [[ "${1:-}" != --root ]]; then
    EXPECTED=${1:?Expected green main SHA}
    RELEASE_RUN=${2:?Release gate run ID}
    INFRA_RUN=${3:?Infrastructure run ID}
    [[ $# == 3 && "$RELEASE_RUN" =~ ^[0-9]+$ && "$INFRA_RUN" =~ ^[0-9]+$ && "$RELEASE_RUN" != "$INFRA_RUN" ]]
    sha_ok "$EXPECTED"
    cd /home/ivital/deye-monitoring-src
    REPO=$PWD OPERATOR=$(id -un)
    REPORT="$HOME/RAKURS-V166-WEB-$(date +%Y%m%d-%H%M%S).log"
    TEMP=$(mktemp)
    exec > >(tee -a "$REPORT") 2>&1
    trap 'rc=$?; rm -f -- "$TEMP"; echo "EXIT_STATUS=$rc"; echo "REPORT=$REPORT"' EXIT
    gituser(){ git -C "$REPO" "$@"; }
    git fetch origin main
    test "$(git rev-parse origin/main)" = "$EXPECTED"
    test "$(git branch --show-current)" = main
    test -z "$(git status --porcelain)"
    load_plan "$EXPECTED"
    case "$(git rev-parse HEAD)" in
        "$BASE"|"$EXPECTED") ;;
        260671456a0c7c4807f209a2c16f1c7d0f6f3453)
            [[ "$BASE" == 9a9a227b79164a056d8980200b7853bf3e050cfc && " ${NEW_FILES[*]} " == *" file_import.py "* ]] ;;
        ea15ebb1e8635966c46221d94c5516ec85329a71|a49005bd10e868a9946eeec56c3d95368f7cd5ca|5b2d322152d923cac6d6cee482e22693b1f4b9dd)
            [[ " ${NEW_FILES[*]} " == *" file_import.py "* || "$BASE" == ea15ebb1e8635966c46221d94c5516ec85329a71 ]]
            git merge-base --is-ancestor HEAD "$EXPECTED" ;;
        *)
            gituser merge-base --is-ancestor "$BASE" HEAD &&
                gituser merge-base --is-ancestor HEAD "$EXPECTED" || { echo UNEXPECTED_LOCAL_HEAD; exit 1; } ;;
    esac
    for RUN in "$RELEASE_RUN" "$INFRA_RUN"; do
        if [[ "$RUN" == "$RELEASE_RUN" ]]; then NAME="RAKURS release gate"; else NAME="RAKURS infrastructure and protocol"; fi
        META=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status --jq '[.workflowName,.headSha,.headBranch,.event,.status]|join("|")')
        [[ "$META" == "$NAME|$EXPECTED|main|push|"* ]]
        if [[ "$META" != *"|completed" ]]; then timeout 1200 gh run watch "$RUN" --repo Ivital/ha-solarman --exit-status; fi
        RESULT=$(gh run view "$RUN" --repo Ivital/ha-solarman --json workflowName,headSha,headBranch,event,status,conclusion --jq '[.workflowName,.headSha,.headBranch,.event,.status,.conclusion]|join("|")')
        echo "$RUN: $RESULT"
        test "$RESULT" = "$NAME|$EXPECTED|main|push|completed|success"
    done
    echo CI_GATE=PASS
    git show "$EXPECTED:$HELPER" > "$TEMP"
    bash -n "$TEMP"
    sudo -v
    git merge --ff-only "$EXPECTED"
    sudo flock -n /run/lock/rakurs-release/deploy.lock bash -s -- --root "$REPO" "$OPERATOR" "$EXPECTED" < "$TEMP"
    exit
fi

[[ $EUID == 0 && $# == 4 ]]
REPO=$2 OPERATOR=$3 EXPECTED=$4
sha_ok "$EXPECTED"
WEB=/opt/rakurs/standalone PUBLIC=/var/www/rakurs-static
VHOST=/etc/nginx/sites-available/rakurs-https.conf
DOMAIN=rakurs.zakryttya.org.ua UNIT=rakurs-standalone.service
SYSTEMD_UNIT=/etc/systemd/system/rakurs-standalone.service
UNITS=(rakurs-poller.service rakurs-decoder.service nginx.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer)
gituser(){ runuser -u "$OPERATOR" -- git -C "$REPO" "$@"; }
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
test "$(gituser branch --show-current)" = main
load_plan "$EXPECTED"
# PV modules are also used by the opt-in forecast worker.
for f in "${FILES[@]}"; do
    case "$f" in
        pv_forecast.py|pv_topology_forecast.py)
            for service in rakurs-pv-hourly.timer rakurs-pv-refresh.service; do
                state=$(systemctl show "$service" -p ActiveState --value)
                [[ "$state" == inactive ]] || { echo "STOP_PV_WORKER_STATE=$service:$state"; exit 1; }
            done
            echo PV_WORKERS_INACTIVE=PASS
            break ;;
    esac
done
WORK=$(mktemp -d)
BACKUP=
ARMED=0
TIMER_PAUSED=0
ALERT_TIMER=rakurs-alert-monitor.timer
ALERT_UNIT=rakurs-alert-monitor.service
ALERT_STATE=/var/lib/rakurs-alerts/state.json
ALERT_JOURNAL=/var/lib/rakurs-alerts/incidents.sqlite3
wait_alert_idle(){
    local state
    for i in {1..60}; do
        state=$(systemctl show "$ALERT_UNIT" -p ActiveState --value) || return 1
        if [[ $state == inactive ]]; then return 0; fi
        if [[ $state != activating && $state != active && $state != deactivating ]]; then return 1; fi
        sleep 1
    done
    return 1
}
restore_monitor(){
    [[ $MONITOR == 1 ]] || return 0
    local tmp
    systemctl stop "$ALERT_TIMER" || return 1
    if [[ "$(systemctl show "$ALERT_UNIT" -p ActiveState --value)" != failed ]]; then
        wait_alert_idle || return 1
    fi
    if [[ $INCIDENT_STORE == 1 ]]; then
        # First migration only. Preserve any new journal for recovery, never discard it.
        local suffix
        for suffix in "" -journal -wal -shm; do
            if [[ -e "$ALERT_JOURNAL$suffix" || -L "$ALERT_JOURNAL$suffix" ]]; then
                mv -- "$ALERT_JOURNAL$suffix" "$BACKUP/incidents.sqlite3$suffix" || return 1
            fi
        done
    fi
    tmp=$(mktemp /var/lib/rakurs-alerts/.restore.XXXXXXXX) || return 1
    cp -p "$BACKUP/alert-state.json" "$tmp" && mv -fT "$tmp" "$ALERT_STATE"
}
PATHS=() ASSETS=()
declare -A SOURCE INODE LINK_COUNT GROUP_FIRST
identity(){
    # Reloading Nginx is allowed only for the pinned HSTS transition. Check
    # its master PID and start timestamp, and keep all other identities exact.
    if (("${#PROXY_FILES[@]}")); then
        systemctl show rakurs-poller.service rakurs-decoder.service rakurs-rollup.timer rakurs-site-rollup.timer rakurs-history-cache.timer -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic
        systemctl show nginx.service -p Id -p MainPID -p ExecMainStartTimestampMonotonic
    else
        systemctl show "${UNITS[@]}" -p Id -p MainPID -p ExecMainStartTimestampMonotonic -p ActiveEnterTimestampMonotonic
    fi
}
https(){ curl --noproxy '*' --resolve "$DOMAIN:443:127.0.0.1" --max-time 8 -sS "$@"; }
http_status(){ https -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/v1/status"; }
ready(){
    for i in {1..15}; do
        if systemctl is-active --quiet "$UNIT" && [[ "$(http_status || true)" == "$HTTP_BASE" ]]; then return 0; fi
        sleep 1
    done
    return 1
}
verify_http(){
    local version=$1 f
    for f in "${ASSETS[@]}"; do
        https -f "https://$DOMAIN/static/$f" -o "$WORK/http.tmp" || return 1
        cmp "$WORK/http.tmp" "$WORK/$version/static/$f" || return 1
        echo "HTTPS_MATCH=$f"
    done
}
verify_hsts(){
    local path status
    for path in /login /api/v1/status /static/rakurs-v7.js; do
        status=$(https -D "$WORK/hsts.headers" -o /dev/null -w '%{http_code}' "https://$DOMAIN$path") || return 1
        case "$path:$status" in
            /login:200|/api/v1/status:303|/api/v1/status:401|/static/rakurs-v7.js:200) ;;
            *) echo "HSTS_UNEXPECTED_STATUS=$path:$status"; return 1 ;;
        esac
        tr -d '\r' < "$WORK/hsts.headers" | grep -Fxi 'Strict-Transport-Security: max-age=31536000' >/dev/null || return 1
        echo "HSTS_MATCH=$path"
    done
}
verify_installed(){
    local version=$1 dst key actual f
    for f in "${NEW_FILES[@]}"; do
        if [[ "$version" == base ]]; then
            [[ ! -e "$WEB/$f" && ! -L "$WEB/$f" ]] || return 1
        else
            [[ -f "$WEB/$f" && ! -L "$WEB/$f" && "$(stat -c %h "$WEB/$f")" == 1 ]] || return 1
            cmp "$WORK/new/$f" "$WEB/$f" || return 1
        fi
    done
    local -A seen=() groups=()
    for dst in "${PATHS[@]}"; do
        cmp "$WORK/$version/${SOURCE[$dst]}" "/$dst" || return 1
        [[ ! -L "/$dst" ]] || return 1
        key=${INODE[$dst]}
        actual=$(stat -c '%d:%i' "/$dst") || return 1
        if [[ -v groups[$key] ]]; then [[ "${groups[$key]}" == "$actual" ]] || return 1; else groups[$key]=$actual; fi
        if [[ -v seen[$actual] ]]; then [[ "${seen[$actual]}" == "$key" ]] || return 1; else seen[$actual]=$key; fi
        [[ "$(stat -c %h "/$dst")" == "${LINK_COUNT[$key]}" ]] || return 1
    done
}
restore(){
    local monitor_rc=0 f
    restore_monitor || monitor_rc=1
    systemctl stop "$UNIT" || return 1
    for f in "${NEW_FILES[@]}"; do rm -f -- "$WEB/$f" || return 1; done
    rm -f -- "${PATHS[@]/#//}" &&
        tar -xpf "$BACKUP/files.tar" -C / &&
        verify_installed base || return 1
    if (("${#SERVICE_FILES[@]}")); then systemctl daemon-reload || return 1; fi
    if (("${#PROXY_FILES[@]}")); then
        nginx -t && systemctl reload nginx || return 1
    fi
    systemctl start "$UNIT" && ready && verify_http base && [[ $monitor_rc == 0 ]]
}
finish(){
    local rc=$?
    trap - EXIT ERR INT TERM
    set +e
    if [[ "$ARMED" == 1 ]]; then
        if restore; then echo ROLLBACK=PASS; else echo "ROLLBACK=FAIL BACKUP=$BACKUP"; fi
        rc=1
    fi
    if [[ "$TIMER_PAUSED" == 1 ]]; then
        if systemctl start "$ALERT_TIMER" && systemctl is-active --quiet "$ALERT_TIMER"; then
            echo MONITOR_TIMER_RESTORED=YES
        else echo MONITOR_TIMER_RESTORE_FAILED; rc=1; fi
    fi
    rm -rf -- "$WORK"
    exit "$rc"
}
trap finish EXIT
trap 'echo "ERROR_LINE=$LINENO"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM

for f in "${FILES[@]}"; do
    mkdir -p "$WORK/base/$(dirname "$f")" "$WORK/new/$(dirname "$f")"
    gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
    if [[ " ${NEW_FILES[*]} " == *" $f "* || "$BASE" == cb7db9e5e9bbcec006903d4fbe16d16b6d30fb60 && ( "$f" == counter_boundary_ledger.py || "$f" == counter_boundary_reader.py ) ]]; then
        [[ ! -e "$WEB/$f" && ! -L "$WEB/$f" ]]
        /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f"
        continue
    fi
    gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
    if [[ "$f" == rakurs-standalone.service ]]; then
        dst="${SYSTEMD_UNIT#/}"; PATHS+=("$dst"); SOURCE[$dst]=$f
    else
        dst="${WEB#/}/$f"; PATHS+=("$dst"); SOURCE[$dst]=$f
    fi
    case "$f" in
        static/*)
            name=${f#static/}
            dst="${PUBLIC#/}/$name"; PATHS+=("$dst"); SOURCE[$dst]=$f
            ASSETS+=("$name")
            if [[ "$f" == *.js ]]; then node --check "$WORK/new/$f"; fi ;;
        *.py)
            /var/lib/rakurs/.venv/bin/python -c 'import sys; p=sys.argv[1]; compile(open(p,"rb").read(),p,"exec")' "$WORK/new/$f" ;;
        *.service)
            systemd-analyze verify "$WORK/new/$f" ;;
    esac
done
if (("${#PROXY_FILES[@]}")); then
    [[ -f "$VHOST" && ! -L "$VHOST" && "$(realpath "$VHOST")" == "$VHOST" ]]
    proxy_match=
    for f in "${PROXY_FILES[@]}"; do
        gituser show "$BASE:$PREFIX/$f" > "$WORK/base/$f"
        gituser show "$EXPECTED:$PREFIX/$f" > "$WORK/new/$f"
        if cmp -s "$WORK/base/$f" "$VHOST"; then
            [[ -z "$proxy_match" ]]
            proxy_match=$f
        fi
    done
    [[ -n "$proxy_match" ]] || { echo UNRECOGNIZED_NGINX_BASELINE; exit 1; }
    nginx -t
    dst="${VHOST#/}"; PATHS+=("$dst"); SOURCE[$dst]=$proxy_match
    echo "PROXY_BASELINE_TEMPLATE=$proxy_match"
fi
for dst in "${PATHS[@]}"; do
    [[ -f "/$dst" && ! -L "/$dst" && "$(realpath "/$dst")" == "/$dst" ]] || { echo "INVALID_BASELINE_PATH=/$dst"; exit 1; }
    cmp "$WORK/base/${SOURCE[$dst]}" "/$dst"
    key=$(stat -c '%d:%i' "/$dst")
    INODE[$dst]=$key
    LINK_COUNT[$key]=$(( ${LINK_COUNT[$key]:-0} + 1 ))
    if [[ -v GROUP_FIRST[$key] ]]; then
        cmp "$WORK/new/${SOURCE[$dst]}" "$WORK/new/${SOURCE[${GROUP_FIRST[$key]}]}"
    else GROUP_FIRST[$key]=$dst; fi
done
# Reject any link to a file outside the exact manifest, rather than break it.
verify_installed base
for f in "${ASSETS[@]}"; do
    if [[ "$f" == app.js || "$f" == app-stable-20261124.js ]]; then cmp "$WORK/new/static/$f" "$WORK/new/static/app-parallel-twin-20261125.js"; fi
done
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
BEFORE=$(identity)
HTTP_BASE=$(http_status)
case "$HTTP_BASE" in 303|401) ;; *) exit 1;; esac
verify_http base
BACKUP=$(mktemp -d /var/backups/rakurs-web.XXXXXXXX)
tar -cpf "$BACKUP/files.tar" -C / "${PATHS[@]}"
tar -dpf "$BACKUP/files.tar" -C /
echo "BACKUP=$BACKUP"
echo BASELINE=PASS
if [[ " ${NEW_FILES[*]} " == *" file_import.py "* ]]; then
    gituser show "$EXPECTED:$PREFIX/ops/prepare_file_import.sh" > "$WORK/prepare_file_import.sh"
    bash "$WORK/prepare_file_import.sh"
fi
replace(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.deploy.XXXXXXXX")
    install -o "$(stat -c %u "$dst")" -g "$(stat -c %g "$dst")" -m "$(stat -c %a "$dst")" "$src" "$tmp"
    mv -fT "$tmp" "$dst"
}
relink(){
    local src=$1 dst=$2 tmp
    tmp=$(mktemp "$(dirname "$dst")/.alias.XXXXXXXX")
    rm "$tmp"; ln "$src" "$tmp"; mv -fT "$tmp" "$dst"
}
if [[ $MONITOR == 1 ]]; then
    systemctl is-active --quiet "$ALERT_TIMER"
    [[ "$(systemctl show "$ALERT_UNIT" -p User --value)" == rakurs ]]
    [[ "$(systemctl show "$ALERT_UNIT" -p ExecStart --value)" == *"standalone.alert_monitor"* ]]
    TIMER_PAUSED=1
    systemctl stop "$ALERT_TIMER"
    wait_alert_idle
    [[ -s "$ALERT_STATE" && ! -L "$ALERT_STATE" && "$(realpath "$ALERT_STATE")" == "$ALERT_STATE" ]]
    cp -p "$ALERT_STATE" "$BACKUP/alert-state.json"
    cmp "$BACKUP/alert-state.json" "$ALERT_STATE"
    if [[ $INCIDENT_STORE == 1 ]]; then
        for suffix in "" -journal -wal -shm; do
            [[ ! -e "$ALERT_JOURNAL$suffix" && ! -L "$ALERT_JOURNAL$suffix" ]] || { echo INCIDENT_STORE_ALREADY_EXISTS; exit 1; }
        done
    fi
    echo MONITOR_BACKUP=PASS
fi
ARMED=1
systemctl stop "$UNIT"
for f in "${NEW_FILES[@]}"; do
    [[ ! -e "$WEB/$f" && ! -L "$WEB/$f" ]]
    install -o "$(stat -c %u "$WEB/app.py")" -g "$(stat -c %g "$WEB/app.py")" -m "$(stat -c %a "$WEB/app.py")" "$WORK/new/$f" "$WEB/$f"
done
for dst in "${PATHS[@]}"; do
    first=${GROUP_FIRST[${INODE[$dst]}]}
    if [[ "$dst" == "$first" ]]; then replace "$WORK/new/${SOURCE[$dst]}" "/$dst"
    else relink "/$first" "/$dst"; fi
done
verify_installed new
echo ALIASES_PRESERVED=PASS
if (("${#PROXY_FILES[@]}")); then nginx -t; fi
if (("${#SERVICE_FILES[@]}")); then
    systemctl daemon-reload
    echo SYSTEMD_DAEMON_RELOAD=PASS
fi
systemctl start "$UNIT"
ready
if (("${#SERVICE_FILES[@]}")); then
    [[ -d /run/rakurs-standalone && ! -L /run/rakurs-standalone ]]
    [[ "$(stat -c '%U:%G:%a' /run/rakurs-standalone)" == rakurs:rakurs:750 ]]
    echo RUNTIME_DIRECTORY=PASS
fi
if (("${#PROXY_FILES[@]}")); then
    systemctl reload nginx
    ready
    verify_hsts
fi
verify_http new
if [[ $MONITOR == 1 ]]; then
    systemctl start "$ALERT_UNIT"
    wait_alert_idle
    runuser -u rakurs -- /var/lib/rakurs/.venv/bin/python -I -B - "$ALERT_STATE" <<'CHECK_MONITOR'
from datetime import datetime, timezone
import json, sys
with open(sys.argv[1]) as f:
    state=json.load(f)
age=(datetime.now(timezone.utc)-datetime.fromisoformat(state["checked_at_utc"])).total_seconds()
pipeline=state["pipeline"]
if not (0<=age<=120 and pipeline["failed_probes"]==[] and
        [s["slot"] for s in pipeline["slots"]]==[1,2] and
        state["telemetry_quality"]["state"]=="available" and
        all(state["rules"][k]["phase"]=="normal" for k in ("mysql","configuration","diagnostics"))):
    raise SystemExit("MONITOR_CHECK_FAILED")
print("MONITOR_CHECK=PASS")
CHECK_MONITOR
    if [[ $INCIDENT_STORE == 1 ]]; then
        [[ -f "$ALERT_JOURNAL" && ! -L "$ALERT_JOURNAL" && "$(stat -c '%U:%a' "$ALERT_JOURNAL")" == rakurs:600 ]]
        /var/lib/rakurs/.venv/bin/python -I -B - "$ALERT_JOURNAL" "$ALERT_STATE" "$BACKUP/alert-state.json" <<'CHECK_INCIDENTS'
import json, sqlite3, sys
from pathlib import Path
from contextlib import closing
from datetime import datetime, timezone
def normalize(item):
    result={k:item.get(k) for k in ("key","label","kind","at","start","reason")}
    for key in ("at","start"):
        if result[key] is not None:
            result[key]=datetime.fromisoformat(result[key]).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
    return json.dumps(result,ensure_ascii=False,sort_keys=True)
with closing(sqlite3.connect(Path(sys.argv[1]).as_uri()+"?mode=ro",uri=True)) as db:
    assert db.execute("PRAGMA quick_check").fetchone()==("ok",)
    canonical=json.loads(db.execute("SELECT payload FROM monitor_state WHERE id=1").fetchone()[0])
    events={normalize(json.loads(row[0])) for row in db.execute("SELECT payload FROM incidents")}
legacy=json.loads(Path(sys.argv[2]).read_text())
seed=json.loads(Path(sys.argv[3]).read_text())
assert canonical==legacy
assert {normalize(e) for e in seed["events"]+canonical["events"]}<=events
print("INCIDENT_MIGRATION=PASS", "legacy_events="+str(len(seed["events"])), "stored_events="+str(len(events)))
CHECK_INCIDENTS
    fi
fi
test "$BEFORE" = "$(identity)"
for service in "$UNIT" "${UNITS[@]}"; do systemctl is-active "$service"; done
test "$(gituser rev-parse HEAD)" = "$EXPECTED"
test "$(gituser rev-parse origin/main)" = "$EXPECTED"
if [[ $MONITOR == 1 ]]; then
    systemctl start "$ALERT_TIMER"
    systemctl is-active --quiet "$ALERT_TIMER"
fi
ARMED=0
TIMER_PAUSED=0
echo "RELEASE_ACCEPTED_SHA=$EXPECTED"
if (("${#PROXY_FILES[@]}")); then
    echo POLLER_DECODER_UNCHANGED=PASS
    echo NGINX_HSTS_RELOAD=PASS
else
    echo POLLER_DECODER_NGINX_UNCHANGED=PASS
fi
echo MYSQL_WRITES=0
echo MODBUS_COMMANDS_SENT=0
echo V166_WEB_MAIN_DEPLOY=PASS
echo "RECOVERY_DIRECTORY=$BACKUP"
