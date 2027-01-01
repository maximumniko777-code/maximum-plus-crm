# MAXIMUM+ CORE — backup and restore runbook

Status: prepared procedure; **no production backup or restore was executed by this document change**.

Project reference: `wzunentagaoebloccxyk`  
PostgreSQL: 17  
Region: `eu-west-1`

## 1. Safety rules

- Never run restore commands against the live production project as a test.
- Never put database passwords, Supabase access tokens, service-role keys, S3 credentials, dumps, or customer files in Git, issues, chat, or a shared cloud folder.
- Store backup material outside the repository, on an encrypted device or encrypted backup destination, with access limited to the owner.
- Treat database dumps as highly sensitive: they can contain Auth user records, password hashes, MFA secrets, and active session/refresh-token data.
- A database restore replaces database state. It can cause downtime and discard newer writes. A restore to production requires a separate explicit owner decision.
- Keep a dated manifest with the project ref, timestamp (UTC), CLI version, PostgreSQL version, file names, sizes, and SHA-256 checksums. Do not include secrets.

## 2. What must be backed up

Database logical dump:
- PostgreSQL roles and grants.
- Application schema, migrations, functions, triggers, RLS settings and policies.
- Application data. Supabase-managed `auth` and `storage` schemas are excluded from the CLI dump and must be exported separately (see below).

Storage objects — separate from the database:
- `crm-receipts` (private).
- `crm-delivery-notes` (private).
- `crm-supplier-imports` (private).
- `crm-product-images` (public-read).

The database stores Storage metadata separately from the underlying object bytes. The Supabase CLI database dump excludes the managed `storage` schema, so both object bytes and bucket/object metadata must be exported separately. The CLI database dump also excludes the managed `auth` schema; Auth users and identities require a separate protected export. Active sessions should not be copied into a restore drill.

Also document separately (never export secrets into Git):
- Auth provider configuration and redirect URLs.
- Render service configuration and environment-variable *names* (not values).
- DNS/domain settings, Telegram webhook setup, and integration endpoints.
- Edge Function source/configuration, if any are introduced later.

## 3. Prepare a protected local backup folder (Windows PowerShell)

Run from a PowerShell window on the owner's trusted Windows computer. Helper scripts are included: `scripts/backup-supabase.ps1` exports database roles/schema/data, and `scripts/backup-storage.ps1` inventories and downloads the four Storage buckets with per-file SHA-256 CSV manifests. Review each script before running it:

```powershell
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmssZ")
$backup = Join-Path $env:USERPROFILE "MAXIMUM-CORE-Backups\$stamp"
New-Item -ItemType Directory -Force -Path $backup | Out-Null
Set-Location $backup
```

Use a drive protected by BitLocker or another full-disk encryption solution. Do not create this folder inside the CRM Git checkout, OneDrive shared folders, or a public directory.

Install/update the official Supabase CLI and Docker Desktop using their official documentation. Authenticate with `supabase login` interactively. Do not paste tokens or database passwords into ChatGPT or commit them.

Before dumping, verify the CLI version and confirm the exact target project reference. Do not use `db push`, `db reset`, `migration repair`, or any restore command during backup.

## 4. Export the production database (read-only)

Use the current Supabase CLI command syntax. Explicitly target the production project reference; do not rely on whichever project happens to be linked. From the repository root, run both scripts in the trusted local terminal: `powershell -ExecutionPolicy Bypass -File .\\scripts\\backup-supabase.ps1` and `powershell -ExecutionPolicy Bypass -File .\\scripts\\backup-storage.ps1`. They create separate dated backup folders. Auth users/identities and Storage metadata still require the separate SQL Editor exports described below. Alternatively, run the database commands below manually:

```powershell
supabase db dump --remote=wzunentagaoebloccxyk -f roles.sql --role-only
supabase db dump --remote=wzunentagaoebloccxyk -f schema.sql
supabase db dump --remote=wzunentagaoebloccxyk -f data.sql --use-copy --data-only
```

If the CLI asks for the database password, enter it only in the trusted local terminal prompt. Do not put it in the command line, script, environment file committed to Git, or chat.

After each command, verify its exit code and that the output file exists and is non-empty. If any command fails, stop; do not call the partial set a valid backup.

Protect the output immediately. These files may include authentication secrets and personal data. Keep the backup encrypted and access-restricted.

## 5. Back up Storage objects separately

First inventory the remote buckets and object paths:

```powershell
supabase storage ls ss:///crm-receipts --recursive --remote=wzunentagaoebloccxyk --experimental
supabase storage ls ss:///crm-delivery-notes --recursive --remote=wzunentagaoebloccxyk --experimental
supabase storage ls ss:///crm-supplier-imports --recursive --remote=wzunentagaoebloccxyk --experimental
supabase storage ls ss:///crm-product-images --recursive --remote=wzunentagaoebloccxyk --experimental
```

Export objects from **all four** buckets, preserving each bucket's complete folder structure. The included `scripts/backup-storage.ps1` performs recursive inventory and download using the Supabase CLI. Alternatively, use an S3-compatible client such as rclone after enabling/configuring S3 access in the Supabase Dashboard. Enabling S3 access and generating credentials are owner-controlled dashboard steps; keep the credentials in a local secret store only.

The CLI supports recursive copy from a remote Storage URI to a local directory. Example for each bucket:

```powershell
New-Item -ItemType Directory -Force -Path ".\\storage\\crm-receipts" | Out-Null
supabase storage cp -r ss:///crm-receipts ".\\storage\\crm-receipts" --remote=wzunentagaoebloccxyk --experimental
```

Repeat for the other three buckets, changing both bucket and local folder. The `--remote=<project-ref>` target must remain explicit. Prefer a non-destructive copy operation to an encrypted local backup destination. Do not use a sync/mirror command with deletion enabled. Confirm that the number of downloaded objects and total bytes match the remote inventory, and calculate SHA-256 checksums for the downloaded files.

### Export managed metadata and Auth users separately

The CLI database dump excludes Supabase-managed `auth` and `storage` schemas. In the Supabase Dashboard SQL Editor, export the required rows from `storage.buckets` and `storage.objects` as CSV, and export `auth.users` and `auth.identities` separately if account recovery is required. These exports are highly sensitive: store them only in the encrypted backup folder and never commit or share them. Do not export or restore active session tables as part of a routine restore drill. Confirm the supported Auth user import/recovery process before relying on these exports as a working authentication backup.

If a bulk export cannot be completed, record the exact bucket and missing paths. Do not describe the backup as complete.

## 6. Create a backup manifest

Record, without secrets:
- UTC start/end time.
- Project ref and PostgreSQL version.
- Supabase CLI version.
- Names, byte sizes and SHA-256 checksums of `roles.sql`, `schema.sql`, and `data.sql`.
- Per-bucket object count, total bytes, and checksum-manifest location.
- Any warnings, failed objects, or omitted components.

A backup is **complete** only when the database dumps and all four Storage buckets are accounted for.

## 7. Restore drill — isolated environment only

Do not restore into production. Use a disposable local Supabase stack or a separately approved isolated project. A Supabase development branch can incur hourly compute charges, so do not create one without explicit cost approval.

Before restore:
1. Verify the backup manifest and every checksum.
2. Confirm the target is not the production project.
3. Confirm PostgreSQL compatibility (production currently runs PostgreSQL 17).
4. Read the current Supabase restore guide for the exact CLI version in use.
5. Ensure the test target is disposable and contains no user data.

Restore roles, schema and data to the isolated database using the official Supabase backup/restore procedure and a single-transaction/stop-on-error restore where supported. Restore Storage objects separately, then validate that private buckets remain private and product images retain the intended public-read behavior.

## 8. Acceptance checklist

A restore drill passes only when all of the following are verified:
- Expected application tables, views, functions, triggers and extensions exist.
- Row counts for selected non-sensitive tables match the manifest snapshot.
- Auth user and identity exports are available and protected; account recovery/import is validated separately. Do not expect the SQL CLI dump to contain Auth users.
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
- No downloadable database dump, separate Auth/Storage metadata export, completed Storage object export, or successful restore drill has yet been verified.

Therefore the backup status remains **NOT YET VERIFIED**. The next operational step is to perform the export on the owner's trusted computer, then run the isolated restore drill. No production schema, data, keys, or service settings were changed by preparing this runbook.

## Official references

- Supabase backups: https://supabase.com/docs/guides/platform/backups
- Backup and restore with CLI: https://supabase.com/docs/guides/platform/migrating-within-supabase/backup-restore
- Storage object downloads: https://supabase.com/docs/guides/storage/management/download-objects
- Supabase CLI storage list: https://supabase.com/docs/reference/cli/supabase-storage-ls
- Supabase CLI storage copy: https://supabase.com/docs/reference/cli/supabase-storage-cp
