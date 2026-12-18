# RAKURS static hygiene audit

Baseline: GitHub `main` at `6ea3eaa76b8e949e4888d9cceb20fbd4c1826970`.

## Findings

`app.js`, `app-stable-20261124.js`, and
`app-parallel-twin-20261125.js` are identical compatibility aliases.
The runtime layout and deployment scripts explicitly manage these names, so
they must not be deleted until the alias contract is replaced.

The following files are not referenced by active HTML templates, but remain
tracked because historical release/repair scripts and regression tests still
read them:

- `app-parallel-20261124.js`
- `app-parallel-archive-20261124.js`
- `parallel-archive-20261124.css`
- `parallel-ui-20261124.css`
- `rakurs-energy-board-20261126.js`
- `rakurs-energy-board-20261126.css`

The new hygiene test makes this status explicit. A later cleanup should first
archive or rewrite the historical consumers, then remove the assets and their
runtime-layout entries in one release.

## Security status

HSTS is already present in the current GitHub `main` configuration for both
standalone HTTPS vhosts. The current policy is host-scoped
(`max-age=31536000`) and intentionally does not yet include
`includeSubDomains` or `preload`.
