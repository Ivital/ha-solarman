# JSONL intake acceptance boundary

Current draft scope: authenticated file receipt, immutable-byte checksum, private filesystem storage, metadata visibility and read-only reconciliation in the independent numeric audit format. It is not an archive restoration service. There is no apply endpoint, no measurement write grant, no import transaction, and no aggregate refresh trigger.

Before deploying the current read-only scope: review the release allowlist for new files; confirm a pinned main release and full CI, validate Nginx and systemd configuration, verify private StateDirectory and rollback plan, run authenticated browser tests with synthetic fixtures, verify unauthorized requests are denied, and confirm no database measurement writes or Modbus commands. No deployment while draft or while only targeted CI has passed.

A full independent import product would require separate reviewed requirements, supported source and provenance contract, independently authorized transaction implementation, and disposable-database acceptance. Do not treat file receipt or a reconciliation report as import authorization.
