# CRM P2 PR 9 ops handoff (#1097)

Forget-me with confirmation, plus duplicate-copy cleanup. Default off.
This PR contains a deletion path. Merge needs Grok's explicit OK.

## Defaults

- `CRM_FORGET_MODE` is `off`, `dry_run`, or `enforce`. Unset or unknown means `off`.
- `CRM_RETENTION_MODE` stays off. The retention timer stays uninstalled.
- Do not restart or redeploy bland-relay from this PR.

## Flow

1. Only the Grok seat with `contact:forget` can call `DELETE /v1/contacts/by-phone?pn=`. Other seats get 403.
2. The default is a preview. It returns a masked number, counts, holds, and a single-use token valid for 10 minutes, tied to the contact and a fingerprint of the affected rows.
3. Chris confirms every forget through Grok. The confirm call sends `dry_run=false`, the token, and `confirmation_ref`. The reference is stored on the privacy audit row.
4. An expired, reused, or stale token returns 409. A changed fingerprint requires a new preview.
5. Enforce deletes only after a completed PR 7 backup. A failed backup deletes nothing.
6. Relay outbox, caller index, and legacy store cleanup uses `forget_pending`. A partial relay failure stays pending and can be retried.

## Deletes and keeps

Deletes the contact, merged duplicates, notes, tasks, interactions, identities, tags, and FTS rows. Vehicle rows stay; their link is moved to the archived fleet party `fleet-unlinked`.

Keeps opt-out and do-not-contact as permanent HMAC tombstones, first-contact audit rows reduced to hash and timestamp, and backups, which are not rewritten.

Contacts with open follow-ups or active or upcoming rentals are held and flagged.

The nightly retention job also redacts duplicate copies of purged interactions in `audit` and `party.ext_json`.

## After merge

Do not enable forget-me, install timers, restart the relay, or create keys unless a separate enable order says so.

When that order comes:

1. Confirm `CRM_FORGET_MODE` is unset or `off`.
2. Run previews only. The tests include 3 synthetic rehearsals; repeat those on fixtures before any real request.
3. Enforce also needs `CRM_P2_BACKUP=on`, the tombstone key file, and the private Drive backup folder.

Rollback: leave `CRM_FORGET_MODE=off`, or revert the merge. Deleted contacts are restored only from a PR 7 backup under a restore order, then later forget tombstones are reapplied.
