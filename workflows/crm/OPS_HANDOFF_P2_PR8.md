# CRM P2 PR 8 ops handoff (#1097)

Nightly 180-day retention, fallback-index mirroring, and anti-reingest checks.
This PR contains a deletion path. Merge needs Grok's explicit OK.

## Defaults

- `CRM_RETENTION_MODE` is `off`, `dry_run`, or `enforce`. Unset or unknown means `off`.
- `CRM_P2_BACKUP` stays off. Enforce cannot delete unless that backup flag is on and the encrypted backup completes.
- `CRM_FORGET_MODE` stays off. Forget is a later PR.
- The timer units `workflows/crm/deploy/crm-retention.service` and `crm-retention.timer` are in the repo and are not installed.

## Behavior

- A whole `interaction` row is a candidate when `occurred_at` is older than 180 days. Exactly 180 days is kept. 179 days is kept. 181 days is a candidate.
- Contacts with an open follow-up, or an active or upcoming rental, are held and flagged. Their old interactions stay.
- The same cutoff and holds apply to `caller_index.sqlite` and `crm_outbox.jsonl`.
- The caller-index on-read purge only reports candidates. It no longer deletes. Lookup still hides rows older than 180 days.
- The first 7 completed nightly runs are forced to dry run, even when enforce is set. The counter is `schema_meta.retention_nightly_runs`.
- The run aborts, and deletes nothing, when candidates exceed 500, or exceed twice the previous night's count plus 50.
- Every deletion requires a completed PR 7 backup first. A failed backup deletes nothing. Existing backups are not rewritten.
- Purged message ids get HMAC tombstones. API writes, ingest replay, importer history, roadside lead events, and caller-index inserts check them.
- Each run writes a `privacy_audit` row with counts and opaque ids only.

## After merge

Do not install the timer, turn retention on, or create keys, Drive folders, or OAuth files unless a separate enable order says so.

When that order comes:

1. Confirm `CRM_RETENTION_MODE` is unset or `off`, and `CRM_P2_BACKUP` is still off.
2. Copy the unit files into the user systemd directory only if the enable order says to install them. Do not enable the timer before the dry-run window is accepted.
3. Run the job by hand with `CRM_RETENTION_MODE=dry_run` and review the report. The first 7 completed runs stay dry runs even if enforce is set later.
4. Enforce also needs `CRM_P2_BACKUP=on`, the existing tombstone key file, and the configured private Drive backup folder. If the backup fails, nothing is deleted.

Rollback: leave `CRM_RETENTION_MODE=off`, or revert the merge. Rows already purged are restored only from a PR 7 backup, and only under a restore order.
