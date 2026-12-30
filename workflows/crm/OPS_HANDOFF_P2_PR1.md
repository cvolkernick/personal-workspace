# CRM P2 (#1097) PR 1: ops hand-off

PR 1 is additive only. It adds schema, deploy units, the relay backup-before-purge
guard, and the bland-relay access log. It adds no CRM deletion path. Retention and
forget-me stay off. **This PR does not deploy anything.** crm-api is not installed
on prism yet, and bland-relay is restarted only after Grok approves, using the
plan below.

## What changed

| Area | Change |
|---|---|
| CRM schema | Version 1 -> 2, additive. `task.interaction_id` (nullable follow-up link). `interaction.purpose`, `placed_by`, `duration_s`, `subject`, `thread_id`. New `tombstone` table (kind + HMAC only; kinds identity, message, opt_out, do_not_contact). New append-only `privacy_audit` table (triggers refuse UPDATE and DELETE). Existing rows are not rewritten. The migration runs on connect and is idempotent. |
| CRM flags | `CRM_RETENTION_MODE` and `CRM_FORGET_MODE`: `off`, `dry_run`, or `enforce`. Unset or unknown means `off`. The crm-api unit sets both to `off`. |
| crm-api unit | `workflows/crm/deploy/crm-api.service`: `StartLimitIntervalSec=300`, `StartLimitBurst=5`. Not installed by this PR. |
| bland-relay caller index | The 180-day purge on lookup and the `CALLER_FORGET_TOKEN` delete first write a SQLite online backup into a mode-700 directory (files 600), check it with `PRAGMA integrity_check`, and write and re-check a SHA-256 sidecar. If the backup fails, the purge is skipped and forget returns 503 `backup_failed` and deletes nothing. Backups older than 30 days are removed; only files named `caller_index.*.sqlite` and their sidecars are touched. |
| Dry run | `CALLER_INDEX_PURGE_DRY_RUN=1` and `CALLER_FORGET_DRY_RUN=1`. CLI, read-only: `python3 ~/bin/caller_context.py --purge-dry-run` and `python3 ~/bin/caller_context.py --backup-only`. Neither prints a phone number. |
| Access log (#1115) | `relay_access.py`: one `access` line per request with method, route name, status, latency_ms, and seat. The route is a fixed name (bland-webhook, fwd-904, send, smsgate, rcs, first-contact, caller-context, meeting-check, media, turo-email, unknown), never the secret path. No query string, phone number, body, header, or token. |
| bland-relay unit | `StartLimitIntervalSec=0` becomes `300` with `StartLimitBurst=5`. |

Backup location: `CALLER_INDEX_BACKUP_DIR`, default `~/.local/state/bland-relay/backups/`.

## Decisions this schema supports (Grok-approved, built in later PRs)

1. Forget-me deletes the whole contact, merged duplicates, and their notes. Vehicles are fleet data: only the person's link to a vehicle is removed. Note: today `vehicle.party_id` is `NOT NULL ... ON DELETE CASCADE`, so a later PR must unlink vehicles before deleting a party. PR 1 does not change that constraint.
2. Forget-me also cleans the relay outbox and legacy store copies. Backups are never rewritten; they age out after 30 days. Opt-out and do-not-contact records are kept forever as HMAC tombstones. First-contact audit rows keep only the hash and timestamp.
3. Backups are kept 30 days in a private Drive folder.
4. The Grok seat is not shared.
5. Chris confirms every forget-me through Grok. Tombstones block re-import forever.
6. Contacts with open follow-ups or active or upcoming rentals are held and flagged, not deleted.
7. The first import backfills to Oct 9, 2026.

The tombstone HMAC key lives outside the repo and outside `crm.db`, in a mode-600 file on prism set by ops in a later PR. No token or key is in this repo.

## Env names (names only)

`CRM_RETENTION_MODE`, `CRM_FORGET_MODE`, `CALLER_INDEX_BACKUP_DIR`, `CALLER_INDEX_PURGE_DRY_RUN`, `CALLER_FORGET_DRY_RUN`, `CALLER_INDEX_PATH`, `BLAND_RELAY_STATE_DIR`. Existing relay tokens are unchanged: `CALLER_CONTEXT_TOKEN`, `CALLER_FORGET_TOKEN`.

## bland-relay deploy and single restart (after merge, only on Grok's approval)

Do not run `install_remote.sh`. Do not use `bland-relay-setkey` (it restarts the unit). One restart only.

### 0. Pre-checks (read-only)

```bash
systemctl --user is-active bland-relay.service
systemctl --user show bland-relay.service -p NRestarts -p ActiveEnterTimestamp -p StartLimitIntervalUSec -p StartLimitBurst
sha256sum ~/bin/bland-relay.py ~/bin/bland_relay.py ~/bin/relay_*.py ~/bin/caller_context.py ~/bin/meeting_check.py ~/bin/post_call.py ~/bin/turo_email.py
```

No Bland call active. The relay exposes no active-call endpoint, so check both:

- Relay journal, last 10 minutes: a Bland post-call webhook arrives only after a call ends, and caller-context is read at call start. If any `caller-context` access line or post-call line is newer than the latest post-call for that call, wait.
  ```bash
  journalctl --user -u bland-relay.service --since "-10 min" --no-pager | grep -E 'caller-context|post-call|post_call' | tail -20
  ```
- Bland call logs, read-only: list recent calls and confirm none has status in progress or no `end_at` / completed state. Use the existing read-only Bland key already on the seat; do not print it. If the Bland check and the journal disagree, wait.

Also pick a quiet window (off-peak, no scheduled call batch running).

### 1. Backups

```bash
stamp=bak-pre-crm-p2-pr1
ts=$(date +%Y%m%d-%H%M%S)
install -d -m 700 ~/backups/bland-relay-$ts
cp -a ~/.local/state/bland-relay/. ~/backups/bland-relay-$ts/state/
install -m 600 ~/.config/bland-relay/env ~/backups/bland-relay-$ts/env
cp -a ~/.config/systemd/user/bland-relay.service ~/backups/bland-relay-$ts/bland-relay.service
for f in bland-relay.py bland_relay.py relay_config.py relay_audit.py relay_sms.py \
  relay_fc.py relay_send.py relay_rcs.py relay_turo.py relay_helm_sms.py relay_autoreply.py relay_media.py relay_http.py \
  caller_context.py meeting_check.py post_call.py turo_email.py bland-relay-setkey send-904 send-904-fc; do
  if [ -f ~/bin/$f ]; then cp -p ~/bin/$f ~/bin/$f.$stamp; fi
done
chmod 700 ~/backups/bland-relay-$ts
( cd ~/backups/bland-relay-$ts && find . -type f -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS && sha256sum -c SHA256SUMS )
sqlite3 ~/.local/state/bland-relay/caller_index.sqlite 'PRAGMA integrity_check;'
```

Record the backup directory, the SHA256SUMS file, and the integrity result. If the integrity check is not `ok`, stop and report.

Online backup of the index as well (includes WAL):

```bash
python3 -c 'import sqlite3,os,sys; s=sqlite3.connect(os.path.expanduser("~/.local/state/bland-relay/caller_index.sqlite")); d=sqlite3.connect(sys.argv[1]); s.backup(d); d.close()' ~/backups/bland-relay-$ts/caller_index.backup.sqlite
chmod 600 ~/backups/bland-relay-$ts/caller_index.backup.sqlite
```

### 2. Copy the deploy set together

From a clean checkout of the merged master commit:

```bash
cp deploy/bland-relay/bland-relay.py deploy/bland-relay/bland_relay.py deploy/bland-relay/relay_*.py \
  deploy/bland-relay/caller_context.py deploy/bland-relay/meeting_check.py deploy/bland-relay/post_call.py \
  deploy/bland-relay/turo_email.py ~/bin/
chmod 755 ~/bin/bland-relay.py
chmod 644 ~/bin/bland_relay.py ~/bin/relay_*.py ~/bin/caller_context.py ~/bin/meeting_check.py ~/bin/post_call.py ~/bin/turo_email.py
test -f ~/bin/relay_access.py
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import bland_relay' ~/bin
install -m 644 deploy/bland-relay/bland-relay.service ~/.config/systemd/user/bland-relay.service
systemctl --user daemon-reload
```

The import check loads every part without starting the server. If it fails, restore before any restart.

Optional, before restart: read-only dry run of the purge against the live index.

```bash
python3 ~/bin/caller_context.py --purge-dry-run
```

### 3. One restart

Repeat the "no Bland call active" check, then:

```bash
systemctl --user restart bland-relay.service
systemctl --user is-active bland-relay.service
systemctl --user show bland-relay.service -p NRestarts -p StartLimitIntervalUSec -p StartLimitBurst
journalctl --user -u bland-relay.service -n 60 --no-pager
```

Expect `active`, the startup lines, and then `access method=... route=... status=... latency_ms=... seat=...` lines as traffic arrives. Confirm no token, secret path, or phone number appears in those lines.

### 4. Rollback

```bash
stamp=bak-pre-crm-p2-pr1
for f in bland-relay.py bland_relay.py relay_config.py relay_audit.py relay_sms.py \
  relay_fc.py relay_send.py relay_rcs.py relay_turo.py relay_helm_sms.py relay_autoreply.py relay_media.py relay_http.py \
  caller_context.py meeting_check.py post_call.py turo_email.py bland-relay-setkey send-904 send-904-fc; do
  if [ -f ~/bin/$f.$stamp ]; then cp -p ~/bin/$f.$stamp ~/bin/$f; fi
done
rm -f ~/bin/relay_access.py
cp -p ~/backups/bland-relay-<ts>/bland-relay.service ~/.config/systemd/user/bland-relay.service
systemctl --user daemon-reload
systemctl --user restart bland-relay.service
systemctl --user is-active bland-relay.service
```

The rollback restart is the only extra restart, and only if the deploy failed. Code rollback does not restore state. The new code only deletes index rows after a verified backup, so if rows were purged or forgotten after deploy and must come back, stop the unit, copy the matching `~/.local/state/bland-relay/backups/caller_index.*.sqlite` (after checking its `.sha256`) or `~/backups/bland-relay-<ts>/caller_index.backup.sqlite` over `caller_index.sqlite`, remove any `-wal`/`-shm` siblings, and start the unit. Restore `~/.config/bland-relay/env` from the backup only if it changed; this deploy does not change it.

## crm-api (not in this deploy)

crm-api stays undeployed. When a later order deploys it: back up `~/.local/share/panamerica-roadside-crm/store.json` first, because the unit's `--export` writes there. If a `crm.db` exists by then, take a SQLite online backup and record its SHA-256 before the first start on schema version 2. The schema change is additive, so rolling code back to schema version 1 leaves the new columns and tables unused.
