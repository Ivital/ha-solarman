# RAKURS JSONL intake deployment procedure — draft, read-only scope

## Scope
Deploy only the file receipt, schema diagnostics and independent read-only reconciliation implemented by PR 298. This release does not provide measurement import, a database apply endpoint, SQL generation, replay, new database grants or aggregate refresh. No claim of complete import readiness is made.

## Gate 1 — live baseline inventory
Run `tests/run_rakurs_jsonl_release_preflight.sh` from the exact reviewed PR commit via the existing operator checkout. The script requires root for reading installed files and effective Nginx configuration, but executes no database commands, writes no installed files, restarts no units, and prints no credentials. It emits source blob identities, static alias inode/link counts, service configuration paths and non-secret properties, the actual Nginx vhost source, inbox metadata and anonymous HTTPS status. Any mismatch, missing prerequisite, or nonstandard link requires review, not an automatic replacement. A COMPLETE_REPORT_ONLY marker is not deployment approval.

## Gate 2 — exact release manifest
Use the baseline report to pin the installed source blobs, the actual Nginx file and unit/drop-in layout. Include all three dashboard aliases and both installed/public copies of each changed static file, templates/index.html, app.py and the new jsonl_intake.py. Identify pre-existing hardlinks and preserve their groups. Select only the active Nginx variant; do not overwrite both example configurations. Use an explicit systemd drop-in or reviewed full-unit transition preserving existing hardening and credentials. No change to MySQL privileges, poller, decoder, rollup or history services. No blanket expansion of the existing web deployment allowlist.

## Gate 3 — release acceptance before mutation
Review exact file list and digests. Require a merged, pinned origin/main SHA, full RAKURS release gate and infrastructure/protocol gate for that SHA on main, and synthetic authenticated browser acceptance in an isolated environment. Targeted pull-request CI is not the full gate. Validate proposed Nginx and systemd configuration and rollback on disposable fixtures. The current draft must not be installed as-is.

## Gate 4 — controlled deployment
Use the existing RAKURS release lock. Verify the exact live baseline again immediately before changes. Back up all files to a root-only directory and verify the backup, including file metadata and hardlink topology. Install only manifest-pinned content. Preserve the Nginx global 64 KiB body limit; permit 20 MiB only at the exact intake route. Provision a private StateDirectory owned by rakurs with mode 0700, and preserve any existing receipts. Validate Nginx configuration before reload and systemd unit before daemon reload. Restart only the web service when necessary and reload Nginx only if its effective configuration changes. Preserve all unrelated services and their startup identities.

## Gate 5 — post-deployment acceptance and rollback
Verify installed hashes, public HTTPS asset equality, unchanged monitoring service identities, anonymous denial, authenticated admin/viewer separation, synthetic JSONL receipt, rejection of duplicate or malformed files, schema report and read-only reconciliation. Confirm no measurement writes or Modbus commands. On any failure, restore the verified backup and previous configuration, reload/restart only the affected services, verify original HTTPS behavior and retain received files for review. No automated deletion of an inbox.

## Current blockers
The existing web-release manifest and helper do not cover the new Python module or Nginx/systemd transition. The live baseline has not yet been inspected and full CI/browser acceptance has not been run. This document and preflight are a release preparation step; no deploy/apply script is authorized by them.
