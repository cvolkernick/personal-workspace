# CRM P2 PR 4: call and SMS ingestion

The local runner drains the relay outbox and polls Bland and SMSGate.
\`CRM_P2_INGEST\` defaults to off and must be \`on\`, \`1\`, or \`true\` to run.
This is separate from the relay's existing \`CRM_INGEST_MODE\`, which controls
whether the relay writes its outbox. Do not change \`CRM_INGEST_MODE\`.

The runner sends no messages, issues no credentials, and does not enable any
service. It never truncates or deletes the outbox. Replaying the outbox is safe
because provider message IDs are deduplicated.

## After merge

No Pi action is required while the flag remains off. A separate deployment
order can:

1. Check holds and back up CRM \`crm.db\` and roadside \`store.json\`.
2. Sync \`~/personal-workspace\`. The CRM runner needs no CRM token.
3. Only when inbound webhook capture is wanted, back up and copy
   \`deploy/bland-relay/relay_http.py\` to \`~/bin/relay_http.py\`, comparing against
   the installed copy first. Restarting the relay requires a separate order.
4. To enable later, under a separate order, put configuration in a private
   mode-600 environment file outside the repository and run from
   \`~/personal-workspace\`:

   \`\`\`bash
   python3 -m workflows.crm.ingest --outbox-only
   python3 -m workflows.crm.ingest
   python3 -m workflows.crm.ingest --loop
   \`\`\`

   The first command above writes data; it only limits the run to the outbox.
   The first import includes records from October 9, 2026, 00:00 ET.

5. Rollback: stop the ingestion runner and unset \`CRM_P2_INGEST\`. If the relay
   hook was installed, restore its backup and restart the relay on a separate
   order. There is no schema migration.

No systemd unit is installed by this change.

## Environment variables

- \`CRM_P2_INGEST\`
- \`CRM_BLAND_API_KEY\`, optional \`CRM_BLAND_API_BASE\`
- \`CRM_SMSGATE_USER\`, \`CRM_SMSGATE_PASS\`, optional \`CRM_SMSGATE_URL\`
- optional \`CRM_SMSGATE_INBOX_URL\` for a separate local SMSGate inbox
- \`CRM_TOMBSTONE_KEY_FILE\`: private mode-600 HMAC key. Not needed while there
  are no tombstones and no key file is configured. If tombstones exist and the
  key is missing, ingestion stops before writing.

Provider pollers run only when their credentials are configured. All provider
requests are GET. Bland SMS pagination is defensive; errors leave that source's
checkpoint unchanged for the next run.

## Tombstone format

Later deletion jobs must use \`workflows.crm.ingest.tombstone_hmac(key, kind, value)\`.
Messages use the canonical provider message ID: raw Bland call ID,
\`smsgate:<id>\`, or \`bland-sms:<id>\`. Identity tombstones use E.164 phone numbers
or lowercased email addresses. Identity, opt-out, and do-not-contact tombstones
block importing that identity; message tombstones block the matching message.

## Data handling

Only one-line scrubbed summaries are stored; ingestion stores no message bodies
or transcripts. A call without a phone number is retained as a separate contact
with no phone identity. QA calls are skipped. Linked follow-ups from the outbox
are created once, with the interaction.
