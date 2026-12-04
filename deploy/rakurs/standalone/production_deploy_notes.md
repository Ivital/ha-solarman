# V85 production acceptance
- Deploy only after all five required CI checks on the exact reviewed head.
- Existing IDs 1 and 2, serials 2603200763 and 2509010154; no new devices.
- Before migration verify full MySQL backup and stop collection. The current database may have changed since the prior cleanup; inspect actual state.
- Apply manual_poll_schema.sql, production_register_inventory.sql, raw_register_events_schema.sql, verified_decode_schema.sql in order. DDL is additive and not transactional. Do not delete history on rollback.
- Use the existing web deployment script on feature/deye-trb145-monitoring after PR merge; it has its own rollback.
- Update isolated poller runtime from exact Git SHA, retaining its credential files, hardening and venv. Enable raw-groups and full scan plus raw register event flags only after successful schema/grants checks.
- commission_production_pair.py verifies both physical serials with FC03 before updating membership. Run only with automatic polling disabled and no concurrent Modbus master.
- Decoder: provision separate restricted account and runtime. Do not enable bindings without current exact firmware and physical evidence; the service with no enabled mappings is idle.
- Acceptance: check two registered devices, both physical identities, actual frames/words/coverage for both IDs, manual cycle and stop/start, raw event changes; validate decoded values and direction separately. Never claim full telemetry while binding count is zero.
