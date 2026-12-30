# CRM P2 PR 5: read-only Panamerica Gmail metadata

\`CRM_P2_GMAIL_INGEST\` defaults to off. It is independent of \`CRM_P2_INGEST\`.
The runner accepts only \`panamerica.cars@gmail.com\` and verifies that the OAuth
grant is exactly \`gmail.readonly\`. All Gmail requests are GET requests; message
requests use \`format=metadata\`. OAuth refresh and token verification use Google's
authorization endpoints and do not change mail.

Stored fields are sender, recipient, timestamp, scrubbed subject, and thread ID.
The summary is the same scrubbed subject. No body, snippet, or attachment is
requested or stored. Because the runner does not read message bodies, it does
not match phone numbers in email signatures. Mail is matched to existing email
identities only. Unmatched mail and outgoing mail with multiple recipients are
skipped. The first import starts October 9, 2026 ET.

## After merge

Nothing is required while the flag is off. On a separate deployment order:

1. Check holds and back up the CRM database and roadside \`store.json\`.
2. Sync \`~/personal-workspace\` and restart only crm-api, leaving it disabled.
3. When separately approved to enable Gmail ingestion, provide a dedicated
   mode-600 OAuth file for \`panamerica.cars@gmail.com\` with only
   \`gmail.readonly\`, and issue a gmail-poller CRM token into a private file:
   \`crm token gmail-poller --out ~/.config/panamerica-crm/gmail-poller.token\`.
4. Set \`CRM_P2_GMAIL_INGEST=on\` for both crm-api and the runner. Restart crm-api
   to pick up its environment, still without enabling the service.
5. Run \`python3 -m workflows.crm.gmail_ingest\` from \`~/personal-workspace\`.
   No timer is installed by this change.

Rollback: turn the flag off, restart crm-api if its environment changed, and
revoke the gmail-poller credential if one was issued. No schema migration.

## Environment variables

- \`CRM_P2_GMAIL_INGEST\`
- \`CRM_GMAIL_TOKEN_FILE\`: Panamerica OAuth JSON. There is no fallback to the
  existing general Gmail token setting.
- \`CRM_GMAIL_POLLER_TOKEN_FILE\`: CRM token for the gmail-poller seat.
- \`CRM_GMAIL_STATE_FILE\`: optional checkpoint path; default
  \`~/.local/state/panamerica-crm/gmail-ingest.json\`.
- \`CRM_TOMBSTONE_KEY_FILE\`: required by crm-api when any tombstones exist.

Token rotation and revocation: see [OPS_HANDOFF_P2_PR2.md](OPS_HANDOFF_P2_PR2.md).
