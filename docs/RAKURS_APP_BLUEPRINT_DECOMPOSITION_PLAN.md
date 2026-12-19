# RAKURS `app.py` decomposition plan

Initial planning baseline: GitHub `main` at `6ea3eaa76b8e949e4888d9cceb20fbd4c1826970`.

## Goal

Reduce the 6,739-line Flask module without changing URLs, authentication,
SQL semantics, JSON schemas, cache rules, response headers, or deployment
layout.

## Current route contract

The current source contains **98 explicitly decorated routes**. The implicit
Flask `static` route is excluded. This baseline is guarded by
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


## Implementation status (GitHub main `6677270551fd069613d68adb7e9f5166d6ff2b33`)

The route ownership migration is complete. The runtime contract still exposes
98 non-static route/method pairs, guarded by `tests/test_rakurs_route_contract.py`.
All seven domain Blueprints register their routes; `app.py` has no direct route
decorators and is now 4,615 lines.

The remaining work is the dependency cleanup after moving the routes:

1. Replace the six Blueprint modules' `from .app import *` imports and runtime
   helper synchronization with an explicit shared dependency interface. The
   alerts/events Blueprint also calls shared helpers through `app.py`.
2. Move direct tests from `app.py` compatibility delegates to their owning
   Blueprint modules. There are currently 74 delegates; remove each one after
   its callers have migrated. The `events()` bridge has a forwarding contract
   test while it remains in place.
3. Reduce `app.py` to application setup, middleware, shared dependencies, and
   Blueprint registration without changing the frozen route contract.

Keep each dependency and test migration bounded by domain, and run the existing
GitHub Actions checks for each change.
