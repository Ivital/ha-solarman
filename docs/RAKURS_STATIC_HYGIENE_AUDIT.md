# RAKURS static hygiene audit

Baseline: GitHub `main` at `6ea3eaa76b8e949e4888d9cceb20fbd4c1826970`.

## Findings

`app.js`, `app-stable-20261124.js`, and
`app-parallel-twin-20261125.js` are identical compatibility aliases.
The runtime layout and deployment scripts explicitly manage these names, so
they must not be deleted until the alias contract is replaced.

The following four files were not referenced by any active HTML template and
have been removed from the repository and from `ops/runtime-layout.json`
(`test_removed_assets_stay_removed` keeps them out):

- `app-parallel-20261124.js`
- `app-parallel-archive-20261124.js`
- `parallel-archive-20261124.css`
- `parallel-ui-20261124.css`

`ops/reconcile_v103_3_web.sh` still lists their historical hashes because it
reconciles one specific past server state; it does not read them from the tree.

Also removed: `app-clarity-20261124.js` and `app-events-20261124.js` together
with the seven historical installers whose `--apply` mode was already disabled
(`deploy_clarity_ui.sh`, `deploy_events_ui.sh`, `deploy_stable_dashboard.sh`,
`deploy_primary_mysql_dashboard.sh`, `deploy_deye_history_and_dashboard.sh`,
`repair_dashboard_assets.sh`, `fix_demo_visibility.sh`) and their `bash -n`
lines in `deye-readonly.yml`.

`deploy_parallel_ui.sh` keeps a `RETIRED` list. Every removed asset is in it, so
the next release deletes these files from the host as well; without that they
would stay on the server because the release copies the live tree.

The legacy energy-board renderer is gone as well:
`rakurs-energy-board-20261126.js` and `.css` are deleted, the unreachable
`RakursEnergyBoard` fallback is removed from the three identical app bundles
(`RakursV7.enabled()` always returns true), and both files are in the
`RETIRED` list so the next release deletes them from the host.

The non-V7 tail of `renderOverview` (KPI deck, insights, quick links, KPI
configurator, twin summary and archived-day blocks) and the helpers only it used
are removed from the bundles. It was reachable only when `rakurs-v7.js` failed to
load; that case now shows the "scheme unavailable" empty state. The `compact`
mode of `renderTrendDeck` has no caller left and is the next candidate.
`tests/test_rakurs_clarity_ui.js` now checks the overview through a
`RakursV7` stub (host element and the options the app passes) instead of the
board DOM. `rakurs-parallel-routes.js` lost one unused `state.energyBoardMode`
assignment, so its pinned `?v=git-...` cache key in the bundles was updated.

## Security status

HSTS is already present in the current GitHub `main` configuration for both
standalone HTTPS vhosts. The current policy is host-scoped
(`max-age=31536000`) and intentionally does not yet include
`includeSubDomains` or `preload`.
