# RAKURS JSONL intake — stage 2 (file receipt only)

- Administrator session and CSRF are checked by the existing authentication layer and the new POST endpoint.
- Browser selects file and hashes locally; explicit POST receives raw JSONL, validates UTF-8, syntax, object records, duplicate keys and checksum.
- Exact endpoint limit 20 MiB, maximum 100,000 records, 1 MiB per row. Other HTTP endpoints keep the existing 64 KiB limit.
- StateDirectory is private; bounded 20-file / 200 MiB quota; digest-keyed duplicate prevention; receipt metadata and byte-identical file persisted on local filesystem, with a process-shared lock.
- GET returns receipt metadata only; no raw file serving, no user-controlled filesystem paths.
- No MySQL measurement writes, SQL generation, archive restoration, register decoding, queue consumer, or changes to database grants. This is not a database import and cannot apply a package.
- A later independently reviewed subsystem must define supported versioned formats, prove source correspondence, and be tested on a disposable database. No automatic promotion from this inbox.
- Deployment is not authorized by this document: existing web-release helper restricts files and service changes. A separate reviewed release manifest, service/nginx validation, CI and live browser acceptance are needed; do not bypass the deployment allowlist.
- Test with synthetic data only. Retention/pruning and operational recovery from a full inbox need review before production.
