# CRM P2 PR 7: encrypted backups, privacy audit, and restore

This change is a local command-line tool. Preview and inventory commands are
read-only. Creating backups and applying restores requires CRM_P2_BACKUP=on,
which is off by default. Retention and forget modes remain off. There is no
deletion command.

## Configuration

- CRM_BACKUP_DIR: optional local directory; default ~/.local/share/panamerica-crm-backups.
  Each run creates a new mode-700 directory containing mode-600 files.
- CRM_BACKUP_GPG_PUBLIC_KEY: exported GPG public key only. Keep the private key off the Pi.
- CRM_BACKUP_GPG_HOME: optional GPG home used for decryption during restore.
- CRM_BACKUP_DRIVE_FOLDER_ID: existing private Google Drive folder.
- CRM_BACKUP_DRIVE_ALLOWED_PRINCIPALS: comma-separated email addresses allowed
  to access that folder. Uploads fail if any other user, domain, or public access exists.
- CRM_BACKUP_DRIVE_TOKEN_FILE: dedicated mode-600 OAuth JSON with refresh_token,
  client_id, and client_secret, authorized for Google Drive.
- CRM_TOMBSTONE_KEY_FILE: existing private tombstone key. Also used to hash
  first-contact audit entries in newly created backup copies.
- BLAND_RELAY_STATE_DIR, CRM_OUTBOX_PATH, CALLER_INDEX_PATH, FC_AUDIT_PATH:
  existing relay locations.
- CRM_BACKUP_LEGACY_DIR: optional legacy directory; default ~/.local/share/panamerica-roadside-crm.
- CRM_BACKUP_EXPORT_PATH: optional export destination after a live full restore.
  Otherwise the current database's active export path is used.

## Commands

Run from the repository root. Backup and restore commands only preview unless
--apply is supplied.

    python3 -m workflows.crm.backup preview
    python3 -m workflows.crm.backup preview --kind forget --contact CONTACT_ID
    python3 -m workflows.crm.backup backup --apply
    python3 -m workflows.crm.backup backup --kind retention --apply
    python3 -m workflows.crm.backup backup --kind forget --contact CONTACT_ID --apply
    python3 -m workflows.crm.backup verify --run RUN_ID
    python3 -m workflows.crm.backup restore --run RUN_ID --output /private/recovery/crm.db --apply
    python3 -m workflows.crm.backup restore --run RUN_ID --full --output /private/recovery/full.db --apply
    python3 -m workflows.crm.backup inventory

Use repeated --include PATH options for additional legacy files or older copies
that an operation affects. Create separate output files inside a private directory.

Backups use SQLite's online API, check database integrity, and upload a
GPG-encrypted bundle and SHA-256 manifest to Drive. Both copies are verified.
If either copy fails, the command fails and the run is not marked complete.
Completed and incomplete backup bundles are never rewritten. Inventory reports
bundles older than the approved 30-day retention period; it does not remove them.

The backup copy of first_contact_audit.jsonl contains only a keyed hash and a
timestamp. The original relay file is not rewritten.

Contacts with open follow-ups or active or upcoming rentals are held and flagged
in retention and forget previews. Rental details are read from party status,
tags, and party.ext_json. An ambiguous booking marker also causes a hold.

## Restore

Turn CRM_RETENTION_MODE and CRM_FORGET_MODE off before restoring.
The default restore copies the current database to a new file and reinserts only
missing rows selected by that backup run. A full snapshot backup used with the
default mode reinserts missing contact-data rows.

For corruption, stop crm-api, the roadside writer, and bland-relay, then run:

    python3 -m workflows.crm.backup restore --run RUN_ID --full --replace-live --writers-stopped --apply

This first creates and verifies a new backup of the current state. If the live
database is unreadable, add --preservation-db PATH pointing to a readable,
current copy containing the latest tombstones and credential revocations.
The corrupted database is preserved in a separate directory.

All restores preserve current tombstones, suppressions, and privacy audit entries.
Forgotten contacts and purged messages remain excluded. Opt-out and do-not-contact
tombstones remain stored and continue to restrict contact. Full restores keep the
current credential table so revoked tokens do not become valid again.
Recovered relay and legacy files are written to a separate recovery directory;
review them before replacing live relay or legacy files while their writers are stopped.

## After merge

Nothing is required while CRM_P2_BACKUP is off. No schema migration or timer is added.
On a separate deployment order, sync the Pi, install GnuPG if needed, create a
dedicated private Drive folder and OAuth credential, and install only the GPG
public key on the Pi. Keep the GPG private key off the Pi.

Rollback: turn CRM_P2_BACKUP off or revert the code. Existing backups remain.
