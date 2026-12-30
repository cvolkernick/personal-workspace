# General CRM (P1)

SQLite system of record for roadside leads, marketplace leads, and vendors.
`workflows/panamerica-roadside-crm/` stays the outreach pipeline. It keeps
writing `FileStore` until `PANAMERICA_ROADSIDE_BACKEND=crm`.

| Item | Value |
|------|--------|
| Database | `~/.local/share/panamerica-crm/crm.db` (WAL, mode 600) |
| API | `python3 -m workflows.crm.api` on `127.0.0.1:8791` |
| Client | `python3 -m workflows.crm.cli` |
| Import | `python3 -m workflows.crm.importer` |
| Service unit | `workflows/crm/deploy/crm-api.service` (ops installs it; this PR does not) |

Only the API process opens `crm.db`. Seat tokens are hashed in `credential`.
`write:*` does not include `delete`. Alexandra's token cannot create a vendor
or delete a party. Audit rows are append-only; `POST`/`PATCH`/`DELETE /v1/audit`
return 405.

`outreach_eligible` is the lead view SMS and call batches read: `type=lead`,
not archived, funnel status `new` or `sms_sent`, primary phone not suppressed.
A landline tag (`error_code=30006`) stays in the view so voice still works, and
the roadside SMS selector skips it. Non-lead types are never selected.

The roadside adapter exports JSON back to the old store path for 30 days after
the database is created. `PANAMERICA_ROADSIDE_BACKEND=file` reads that JSON (or
the `.bak-p1` backup) and does not open `crm.db`.

```bash
python3 -m unittest discover -s workflows/crm/tests -v
python3 -m unittest discover -s workflows/panamerica-roadside-crm/tests -v
```

No live SMS. `PANAMERICA_ROADSIDE_COPY_APPROVED` stays unset.
Importer `--dry-run` uses a throwaway database. `--backup` copies the roadside
JSON to `store.json.bak-p1` once and never writes that file again.

Per-seat tokens, revocation, and rotation: see [OPS_HANDOFF_P2_PR2.md](OPS_HANDOFF_P2_PR2.md).

## Phone lookup and caller context (#1097 PR 3)

`GET /v1/contacts/by-phone?pn=<phone>&limit=5` normalizes the input to E.164
and reads an active contact. Numbers without an international prefix are US
numbers. International numbers must start with `+` (encode as `%2B` in URLs)
or `011`. `phone` is an alias for `pn`. The limit defaults to 5 and is capped
at 20. Unknown or archived contacts return 404; invalid input returns 400.

The `caller-context` seat can only use this GET route, in addition to its
identity and health checks. Its response contains the caller type, Turo flag,
up to five open follow-ups, and recent calls and texts from the last 180 days.
If an interaction has no recorded purpose, its scrubbed summary is used.
Other seats with the existing phone or party read permissions also receive the
selected contact's basic details. No lookup response returns message bodies,
transcripts, identity values, notes, or vehicle records. Free text is scrubbed,
and records belonging to other contacts are excluded. Email interactions are
available in filtered form to internal CRM seats only.

This endpoint does not write or delete data and needs no schema migration.
It adds no credentials and changes no feature flags or service settings.
Rollback is a code revert.

Call and SMS ingestion (default off): see [OPS_HANDOFF_P2_PR4.md](OPS_HANDOFF_P2_PR4.md).

Read-only Gmail metadata ingestion (default off): see [OPS_HANDOFF_P2_PR5.md](OPS_HANDOFF_P2_PR5.md).

Outbound purposes and follow-ups (default off): see [OPS_HANDOFF_P2_PR6.md](OPS_HANDOFF_P2_PR6.md).

Encrypted backups, privacy audit, and restore (default off): see [OPS_HANDOFF_P2_PR7.md](OPS_HANDOFF_P2_PR7.md).
Nightly 180-day retention (default off): see [OPS_HANDOFF_P2_PR8.md](OPS_HANDOFF_P2_PR8.md).
Forget-me with confirmation (default off): see [OPS_HANDOFF_P2_PR9.md](OPS_HANDOFF_P2_PR9.md).
