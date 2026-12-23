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

These two are still not referenced by templates but remain tracked, because
`deploy_parallel_ui.sh` (RETIRED list, `node --check`) and
`tests/test_rakurs_clarity_ui.js` / `tests/test_rakurs_mobile_nav.js` still
read them:

- `rakurs-energy-board-20261126.js`
- `rakurs-energy-board-20261126.css`

Removing them requires editing those consumers in the same release.

## Security status

HSTS is already present in the current GitHub `main` configuration for both
standalone HTTPS vhosts. The current policy is host-scoped
(`max-age=31536000`) and intentionally does not yet include
`includeSubDomains` or `preload`.
