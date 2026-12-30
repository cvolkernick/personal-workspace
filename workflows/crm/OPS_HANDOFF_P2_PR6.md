# CRM P2 PR 6: outbound purposes and follow-ups

CRM_P2_FOLLOWUPS defaults to off and is independent of the ingestion flags.
While it is off, existing CRM behavior is unchanged and the new endpoints return 404.

When enabled, direct outbound interaction records must include one of:
first_contact, sales_outreach, follow_up, reply, rental, storage, vendor,
appointment, support, owner_management, billing, other. This vocabulary is
approved. owner_management covers owner prospects and managed-car owners.
billing covers tolls, invoices, deposits, and payouts. It can be sent as purpose
or metadata.purpose.

Automated and historical records from the relay, pollers, Gmail, and importers
are retained. A missing purpose is stored as "not recorded". A descriptive
purpose outside the fixed list is retained after PII scrubbing and flagged as
invalid. GET /v1/interactions/purpose-flags lists flagged outbound interactions,
including historical rows, and those involving suppressed contacts.
Existing rows are not rewritten when the flag is turned on.

## Follow-up endpoints

- POST /v1/followups or POST /v1/contacts/{id}/followups
- GET /v1/followups?status=open&assignee=chris
- GET /v1/contacts/{id}/followups?status=open
- POST /v1/followups/{id}/complete
- PATCH /v1/followups/{id}/assignee with {"assignee_seat": "chris"}

Assignees are chris, grok, alexandra, buzz, and roadside-pipeline.
Follow-ups use the existing task table and can link to an interaction with
interaction_id.

New follow-ups and reassignment are refused for opted-out, suppressed, archived,
or tombstoned contacts. Existing follow-ups show current outreach eligibility,
based on outreach_eligible plus additional suppression and tombstone checks.
An existing follow-up can still be completed after an opt-out.
The outreach_eligible view covers only leads in the initial sales funnel.
Other unsuppressed contacts, such as customers and vendors, can have internal
follow-ups, but those follow-ups are marked outreach_eligible=false.

The CRM sends no SMS, calls, or email. This change adds no deletion endpoint.

## After merge

Nothing is required while the flag is off. On a separate deployment order:

1. Check holds and back up crm.db and the roadside store.json.
2. Sync ~/personal-workspace to master.
3. Restart only crm-api, leaving the service disabled.
4. Verify that only 127.0.0.1:8791 listens, /health returns 200, and
   unauthenticated /v1/whoami returns 401.

To enable later, on a separate order, set CRM_P2_FOLLOWUPS=on
for crm-api and for any ingestion or importer runner, and restart crm-api.
Existing CRM seat tokens are sufficient. If tombstones exist, crm-api needs the
existing CRM_TOMBSTONE_KEY_FILE.

Rollback: turn CRM_P2_FOLLOWUPS off and restart crm-api, or revert the code.
No schema migration, credentials, or timer are added.
