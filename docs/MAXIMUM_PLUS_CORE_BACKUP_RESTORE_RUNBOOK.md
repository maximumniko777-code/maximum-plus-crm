# MAXIMUM+ CORE — backup and restore runbook

Status: prepared procedure; **no production backup or restore was executed by this document change**.  
Project reference: `wzunentagaoebloccxyk`  
PostgreSQL: 17.12.0.002  
Region: `eu-west-1`

## 1. Safety rules

- Never run restore commands against the live production project as a test.
- Never put database passwords, Supabase access tokens, service-role keys, S3 credentials, dumps, or customer files in Git, issues, chat, or a shared cloud folder.
- Store backup material outside the repository, on an encrypted device or encrypted backup destination, with access limited to the owner.
- The standard Supabase CLI database dump excludes Supabase-managed schemas including `auth` and `storage`. Do not describe the CLI dump as containing Auth users, password hashes, MFA secrets, or active sessions.
- Auth user recovery is a separate, sensitive process. Do not assume that exporting `auth.users` / `auth.identities` as CSV provides a supported or complete restore path. Confirm the currently supported Auth export/import procedure before collecting those records. Do not export active sessions for a routine restore drill.
- A database restore replaces database state. It can cause downtime and discard newer writes. A restore to production requires a separate explicit owner decision.
- Keep a dated manifest with the project ref, timestamp (UTC), CLI version, PostgreSQL version, file names, sizes, and SHA-256 checksums. Do not include secrets.

## 2. What must be backed up

Database logical dump:
- PostgreSQL roles and grants.
- Application schema, migrations, functions, triggers, RLS settings and policies that are included by the CLI dump.
- Application data.
- Note: Supabase-managed `auth` and `storage` schemas are excluded by the standard CLI database dump. Customizations on managed schemas may require a separate schema-diff/export procedure; inspect the current CLI behavior and project customizations.

Storage objects — separate from the database:
- `crm-receipts` (private).
- `crm-delivery-notes` (private).
- `crm-supplier-imports` (private).
- `crm-product-images` (public-read).

The database stores Storage metadata separately from underlying object bytes. Back up object bytes and bucket/object metadata separately. Preserve bucket privacy/public-read settings.

Also document separately (never export secrets into Git):
- Auth provider configuration and redirect URLs.
- Render service configuration and environment-variable *names* (not values).
- DNS/domain settings, Telegram webhook setup, and integration endpoints.
- Edge Function source/configuration, if any are introduced later.

## 3. Prepare a protected local backup location (Windows PowerShell)

Run from a PowerShell window on the owner's trusted Windows computer. The scripts create their own uniquely timestamped folders under this root; **do not create a separate timestamp folder or change into it first**:

```powershell
$backupRoot = Join-Path $env:USERPROFILE "MAXIMUM-CORE-Backups"
New-Item -ItemType Directory -Force -Path $backupRoot | Out-Null
```

Use a drive protected by BitLocker or another full-disk encryption solution. Do not use the CRM Git checkout, OneDrive shared folders, or a public directory.

Install/update the official Supabase CLI and Docker Desktop using their official documentation. Authenticate with `supabase login` interactively. Do not paste tokens or database passwords into ChatGPT or commit them.

Before dumping, verify the CLI version and confirm the exact target project reference. Do not use `db push`, `db reset`, `migration repair`, or any restore command during backup.

## 4. Export the production database (read-only)

Use the current Supabase CLI command syntax. Explicitly target the production project reference; do not rely on whichever project happens to be linked. From the repository root, run both scripts in the trusted local terminal:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\backup-supabase.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\backup-storage.ps1
```

They create separate dated backup folders under `%USERPROFILE%\MAXIMUM-CORE-Backups`. The two folders must be associated by timestamp and recorded together in an owner-maintained backup record. The database script exports roles/schema/data only; Storage objects and managed-schema metadata are separate.

Alternatively, run the database commands below manually:

```powershell
supabase db dump --remote=wzunentagaoebloccxyk -f roles.sql --role-only
supabase db dump --remote=wzunentagaoebloccxyk -f schema.sql
supabase db dump --remote=wzunentagaoebloccxyk -f data.sql --use-copy --data-only
```

If the CLI asks for the database password, enter it only in the trusted local terminal prompt. Do not put it in the command line, script, environment file committed to Git, or chat.

After each command, verify its exit code and that the output file exists and is non-empty. If any command fails, stop; do not call the partial set a valid backup. The database script's manifest records a placeholder PostgreSQL version; verify the actual target version independently and record it in the owner backup record.

Protect the output immediately. These files may contain sensitive business and customer data. Keep the backup encrypted and access-restricted.

## 5. Back up Storage objects separately

First inventory the remote buckets and object paths:

```powershell
supabase storage ls ss:///crm-receipts --recursive --remote=wzunentagaoebloccxyk --experimental
supabase storage ls ss:///crm-delivery-notes --recursive --remote=wzunentagaoebloccxyk --experimental
supabase storage ls ss:///crm-supplier-imports --recursive --remote=wzunentagaoebloccxyk --experimental
supabase storage ls ss:///crm-product-images --recursive --remote=wzunentagaoebloccxyk --experimental
```

Export objects from **all four** buckets, preserving each bucket's complete folder structure. The included `scripts/backup-storage.ps1` performs recursive inventory and download using the Supabase CLI. It creates an `INCOMPLETE.txt` marker first and writes `COMPLETE.txt` only after all four buckets have been processed and the expected inventory/checksum files exist. This marker means the script completed its copy workflow; it does **not** prove remote/local object reconciliation or metadata backup.

The CLI supports recursive copy from a remote Storage URI to a local directory. Example:

```powershell
New-Item -ItemType Directory -Force -Path ".\storage\crm-receipts" | Out-Null
supabase storage cp -r ss:///crm-receipts ".\storage\crm-receipts" --remote=wzunentagaoebloccxyk --experimental
```

Repeat for the other three buckets, changing both bucket and local folder. Keep the remote project reference explicit. Do not use a sync/mirror command with deletion enabled.

**Manual reconciliation is mandatory:** compare every remote inventory path with the corresponding local relative path; verify object counts and total bytes. The CLI listing output's non-empty line count is diagnostic only and must not be treated as an object count without confirming its format. Investigate missing, extra, or failed objects before marking the Storage export verified. SHA-256 checksums prove the integrity of the local files after download; they do not independently prove that the remote source was fully enumerated.

### Managed metadata and Auth recovery

The standard CLI database dump excludes managed `auth` and `storage` schemas. Export the required `storage.buckets` and `storage.objects` metadata using a documented, supported, protected process. Store exports only in the encrypted backup destination; never commit or share them.

Do not treat a raw SQL Editor export of `auth.users` and `auth.identities` as a verified Auth backup or restore method. First confirm the supported Auth user export/import or recovery workflow for the current Supabase platform. Do not export or restore active session tables as part of a routine restore drill. If no supported recovery path is verified, explicitly record Auth recovery as an outstanding limitation.

If a bulk export cannot be completed, record the exact bucket and missing paths. Do not describe the backup as complete.

## 6. Create and verify a backup manifest

Record, without secrets:
- UTC start/end time.
- Project ref and actual PostgreSQL version.
- Supabase CLI version.
- Names, byte sizes and SHA-256 checksums of `roles.sql`, `schema.sql`, and `data.sql`.
- Per-bucket object count, total bytes, and checksum-manifest location.
- Whether remote inventory and local paths/counts were reconciled.
- Storage bucket/object metadata export status.
- Auth recovery method and whether it has been validated.
- Any warnings, failed objects, or omitted components.

A backup is **verified complete** only when database dumps, all four Storage buckets, managed Storage metadata, and documented recovery limitations have been accounted for. A script's `COMPLETE.txt` marker alone is not sufficient.

## 7. Restore drill — isolated environment only

Do not restore into production. Use a disposable local Supabase stack or a separately approved isolated project. A Supabase development branch or hosted project can incur charges, so do not create one without explicit cost approval.

Before restore:
1. Verify the backup manifest and every checksum.
2. Confirm the target is not the production project.
3. Confirm PostgreSQL compatibility (production currently runs PostgreSQL 17.12.0.002).
4. Read the current Supabase restore guide for the exact CLI version in use.
5. Ensure the test target is disposable and contains no user data.
6. Review default privileges on the restore target: Supabase documents that restored objects may inherit target default privileges. Revoke unintended defaults before restoring where applicable.

Restore roles, schema and data to the isolated database using the official Supabase backup/restore procedure and stop-on-error behavior where supported. Restore Storage objects separately, then validate that private buckets remain private and product images retain the intended public-read behavior. Do not claim Auth recovery is proven unless the supported user recovery/import process has been tested independently.

## 8. Acceptance checklist

A restore drill passes only when all of the following are verified:
- Expected application tables, views, functions, triggers and extensions exist.
- Row counts for selected non-sensitive tables match the manifest snapshot.
- Auth recovery limitations are documented; if Auth recovery is in scope, the supported export/import process is independently validated.
- RLS is enabled where expected; grants and policies match the source inventory.
- Private Storage buckets reject unauthenticated reads; signed access works for authorized users.
- Product image URLs behave as intended.
- CRM application starts against the isolated restore and read-only smoke checks pass.
- No production URL, key, webhook, or customer notification was changed during the drill.

Record actual measured recovery time and the newest recovered timestamp. Do not claim RPO/RTO targets until tested.

## 9. Current state and next action

At the time this runbook was prepared:
- The production project was reported `ACTIVE_HEALTHY`.
- The database and Storage inventory was inspected read-only.
- Four Storage buckets were confirmed; three private and one public-read.
- No downloadable database dump, verified managed Storage metadata export, completed and reconciled Storage object export, validated Auth recovery workflow, or successful restore drill has yet been verified.

Therefore the backup status remains **NOT YET VERIFIED**. The next operational step is to perform the export on the owner's trusted computer, reconcile all Storage objects, then run the isolated restore drill. No production schema, data, keys, or service settings were changed by preparing this runbook.

## Official references

- Supabase backups: https://supabase.com/docs/guides/platform/backups
- Backup and restore with CLI: https://supabase.com/docs/guides/platform/migrating-within-supabase/backup-restore
- Storage object downloads: https://supabase.com/docs/guides/storage/management/download-objects
- Supabase CLI storage list: https://supabase.com/docs/reference/cli/supabase-storage-ls
- Supabase CLI storage copy: https://supabase.com/docs/reference/cli/supabase-storage-cp
