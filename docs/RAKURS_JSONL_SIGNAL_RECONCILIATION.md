# JSONL numeric signal reconciliation (read-only)

Independent format: rakurs.signal-audit.v1. Every row has exactly format, device_id, signal_id, observed_at_utc, value_decimal. UTC timestamps require six fractional digits and Z; decimal strings preserve up to nine fractional digits; null is permitted. No more than 1000 rows, no duplicate keys. Older recovery-package formats are not accepted by this diagnostic.

Only exact primary keys of rakurs_samples are queried, once per file. Report is aggregate counts (matched, missing, conflicting); no generated insert plan, source proof validation, update, or replay. An absent row is an observation, not eligibility for insertion. Access is administrator-only; received bytes are rehashed before query. No changes to grants, historical evidence, or measurements. Test fixtures are synthetic.

The draft release remains unapproved for deployment. Full CI, browser acceptance, and deployment manifest review are still required.
