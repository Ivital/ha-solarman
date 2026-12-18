# RAKURS `app.py` decomposition plan

Baseline: GitHub `main` at `6ea3eaa76b8e949e4888d9cceb20fbd4c1826970`.

## Goal

Reduce the 6,739-line Flask module without changing URLs, authentication,
SQL semantics, JSON schemas, cache rules, response headers, or deployment
layout.

## Current route contract

The current source contains 89 explicitly decorated routes:

- `app.py`: 79
- `auth.py`: 4
- `config_api.py`: 6

The implicit Flask `static` route is excluded. This baseline is guarded by
`tests/test_rakurs_route_contract.py`.

## Migration rules

1. Keep `deploy.rakurs.standalone.app.app` as the compatibility entry point.
2. Move one bounded domain per release.
3. Preserve endpoint names, decorators, methods, status codes, headers, error
   mapping, and `g`/cache instrumentation.
4. Move HTTP orchestration first; keep existing SQL/query modules unchanged.
5. Run the route guard, Python/JS tests, Nginx CI, security DB CI, and browser
   gate for every migrated slice.

## Target layout

```text
deploy/rakurs/standalone/
  app.py
  web/
    __init__.py
    dependencies.py
    alerts_events/routes.py
    weather_pv/routes.py
    archive_modbus/routes.py
    grid_load/routes.py
    battery/routes.py
    parallel/routes.py
```

## Migration order

1. `alerts_events` — smallest bounded surface.
2. `weather_pv` — clear read-only boundary.
3. `archive_modbus` — grouped archive APIs.
4. `grid_load` — shared energy/cache dependencies.
5. `battery` — paired-device coupling.
6. `parallel` — largest and most central domain, last.

## Definition of done

`app.py` contains only application setup, middleware, shared error handling,
dependency wiring, and Blueprint registration. All route contracts remain
unchanged and the existing runtime layout deploys without special cases.
