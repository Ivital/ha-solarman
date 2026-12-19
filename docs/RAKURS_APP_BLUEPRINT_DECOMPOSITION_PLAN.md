# RAKURS `app.py` decomposition plan

Initial planning baseline: GitHub `main` at `6ea3eaa76b8e949e4888d9cceb20fbd4c1826970`.

## Goal

Reduce the 6,739-line Flask module without changing URLs, authentication,
SQL semantics, JSON schemas, cache rules, response headers, or deployment
layout.

## Current route contract

The runtime exposes **98 non-static route/method pairs**, including 79 routes
owned by seven domain Blueprints. The contract and direct handler ownership
are guarded by `tests/test_rakurs_route_contract.py`.

## Migration rules

1. Keep `deploy.rakurs.standalone.app.app` as the compatibility entry point.
2. Group related changes into reviewable releases with full regression coverage.
3. Preserve endpoint names, decorators, methods, status codes, headers, error
   mapping, and `g`/cache instrumentation.
4. Move HTTP orchestration first; keep existing SQL/query modules unchanged.
5. Run the route guard and full Python/JS and browser regression in GitHub
   Actions before merging changes to `app.py` or domain Blueprints; run the
   infrastructure gate on main.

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


## Implementation status

The initial route migration is complete: all 79 application-domain routes
are implemented by seven dedicated Blueprint modules. `app.py` has no direct
route decorators and the 98-route runtime contract is unchanged.

### Explicit dependency phase

All seven Blueprints now register their own handler functions directly.
The six wildcard imports from `app.py` and the runtime synchronization of
Blueprint module globals have been removed. Standard-library and Flask
imports are explicit; the shared application helpers used by each handler
are named in local imports. These imports resolve at call time, preserving
the existing test patch points without changing shared module state.

The 74 compatibility delegates in `app.py` remain as simple forwards while
existing callers migrate. This phase makes the next extraction safe and
reviewable; the shared database, cache, validation, analytics and archive
helpers are still implemented in `app.py`.

### Remaining work

1. Inventory the callers of the 74 delegates, migrate direct tests to their
   route owners, and retire the delegates with no remaining callers.
2. Extract shared services by responsibility (database access, cache and
   instrumentation, validation/serialization, analytics and archive reads),
   preserving explicitly identified patch points during each move.
3. Update the runtime file inventory for new modules and keep deployment,
   authorization, SQL and API behavior covered by the release gates.

The goal remains an `app.py` containing application construction, middleware,
error mapping, dependency wiring and Blueprint registration.
