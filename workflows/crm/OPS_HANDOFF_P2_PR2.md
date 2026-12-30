# CRM P2 (#1097) PR 2: tokens and scopes

This PR adds per-seat credentials and scope checks. It adds no schema migration and
no deletion path. CRM_RETENTION_MODE and CRM_FORGET_MODE remain off by default.
No live credential was issued as part of this change.

| Seat | Access |
|---|---|
| grok | Existing access plus explicit contact:forget. The seat is not shared: one active credential, plus one temporary credential during rotation. |
| buzz | Existing access plus read:phone. |
| relay | Write interactions and create tasks linked to an interaction through interaction_id. |
| gmail-poller | Ingest Gmail email metadata only. No bodies, no reads. |
| caller-context | read:caller-context only. The full phone lookup arrives in PR 3. |
| retention | In-process only. Cannot receive a token. |
| alexandra, chris, roadside-pipeline | Existing scopes unchanged. |

The stored credential decides the scopes. X-CRM-Scope is ignored. contact:forget
is accepted only for an issued grok credential that explicitly holds it; no
wildcard grants it. DELETE /v1/contacts/by-phone checks this scope and currently
returns 501 to Grok without deleting anything. The legacy DELETE /v1/parties/{id}
route is disabled: 403 without the delete scope, otherwise 410.

Existing credentials are not upgraded automatically. Rotate an existing grok or
buzz credential with --refresh-scopes to give it the new default scopes.

## Local commands

Run from the repository root. Commands refuse a missing database and print only
credential metadata.

```bash
install -d -m 700 ~/.config/panamerica-crm
crm() { python3 -m workflows.crm.cli --db "$HOME/.local/share/panamerica-crm/crm.db" "$@"; }

# Generate a token into a new mode-600 file outside any git repository.
crm token relay --out ~/.config/panamerica-crm/relay.token

# Or register a token supplied on stdin.
# <secret-source> | crm token buzz --from-stdin

crm token-list
crm token-verify --file ~/.config/panamerica-crm/relay.token
crm token-revoke <credential-id>

# Rotation: both credentials work until the old one is revoked.
crm token-rotate <old-id> --out ~/.config/panamerica-crm/relay-next.token
# Update that one client, then verify:
crm token-verify --file ~/.config/panamerica-crm/relay-next.token
crm token-finish-rotation <old-id> --new <new-id>
```

GET /v1/whoami on crm-api returns the authenticated seat and scopes and can verify
a client over HTTP. Files hold the raw token followed by a newline. They are never
overwritten.

For the relay, pipe the file into bland-relay-setkey CRM_API_TOKEN. That command
restarts bland-relay, so do it only in an approved window with no active call.
The relay's CRM token is separate from the Bland-facing CALLER_CONTEXT_TOKEN.

## After merge

Nothing on the Pi is required for the merge itself. With a separate deploy order:

1. Check holds. Back up ~/.local/share/panamerica-crm/crm.db with SQLite's online
   backup API into a private directory, record its SHA-256, and back up
   ~/.local/share/panamerica-roadside-crm/store.json.
2. Confirm ~/personal-workspace contains this merge.
3. If crm-api is running, restart only crm-api with systemctl --user restart
   crm-api.service. Do not enable it. Confirm it listens on 127.0.0.1:8791,
   /health returns 200, and an unauthenticated /v1/whoami returns 401.
4. Issue live credentials only under a separate approval.
5. Rollback: deploy the previous code and restart crm-api. Credentials created by
   this PR remain stored. If rolling back, revoke any new restricted-seat tokens
   first, because older code does not enforce the new route restrictions.
