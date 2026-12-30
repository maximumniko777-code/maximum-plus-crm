[CmdletBinding()]
param(
    [string]$ProjectRef = "wzunentagaoebloccxyk",
    [string]$BackupRoot = (Join-Path $env:USERPROFILE "MAXIMUM-CORE-Backups")
)

$ErrorActionPreference = "Stop"

if (-not (Get-Command supabase -ErrorAction SilentlyContinue)) {
    throw "Supabase CLI is not installed. Install it from the official Supabase CLI documentation."
}

$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmssfffZ")
$backupDir = Join-Path $BackupRoot $stamp
if (Test-Path -LiteralPath $backupDir) {
    throw "Backup destination already exists; refusing to overwrite: $backupDir"
}
New-Item -ItemType Directory -Force -Path $backupDir | Out-Null

Write-Host "Backup destination: $backupDir"
Write-Host "Target project: $ProjectRef"
Write-Warning "Database dumps may contain customer records, staff data, and encrypted integration credentials. Store this folder only on encrypted, access-restricted storage."
Write-Warning "This script exports database roles, schema, and data only. Storage object files must be exported separately."

Push-Location $backupDir
try {
    $commands = @(
        @{ Name = "roles.sql"; Args = @("db", "dump", "--remote=$ProjectRef", "-f", "roles.sql", "--role-only") },
        @{ Name = "schema.sql"; Args = @("db", "dump", "--remote=$ProjectRef", "-f", "schema.sql") },
        @{ Name = "data.sql"; Args = @("db", "dump", "--remote=$ProjectRef", "-f", "data.sql", "--use-copy", "--data-only") }
    )

    foreach ($command in $commands) {
        Write-Host "Exporting $($command.Name)..."
        $cliArgs = $command.Args
        & supabase @cliArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Supabase CLI failed while exporting $($command.Name) (exit code $LASTEXITCODE). Partial backup is NOT valid."
        }

        $file = Join-Path $backupDir $command.Name
        if (-not (Test-Path -LiteralPath $file) -or (Get-Item -LiteralPath $file).Length -le 0) {
            throw "Expected non-empty backup file was not created: $($command.Name)"
        }
    }

    $files = Get-ChildItem -File | ForEach-Object {
        $hash = Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256
        [ordered]@{
            name = $_.Name
            bytes = $_.Length
            sha256 = $hash.Hash
        }
    }

    $manifest = [ordered]@{
        project_ref = $ProjectRef
        generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
        supabase_cli_version = ((& supabase --version 2>&1) | Out-String).Trim()
        postgres_version = "VERIFY CURRENT TARGET VERSION BEFORE RESTORE"
        database_exports = $files
        auth_schema = "NOT EXPORTED — Supabase-managed auth schema is excluded from db dump; export auth.users and auth.identities separately if account recovery is required"
        storage_metadata_and_objects = "NOT EXPORTED — separately export storage.buckets and storage.objects metadata and run backup-storage.ps1 for object bytes"
        restore_test = "NOT RUN"
    }

    $manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $backupDir "manifest.json") -Encoding UTF8
    Write-Host "Database export finished. Verify manifest.json and separately export Storage objects before calling this a complete backup."
    Write-Host "Backup folder: $backupDir"
}
finally {
    Pop-Location
}
