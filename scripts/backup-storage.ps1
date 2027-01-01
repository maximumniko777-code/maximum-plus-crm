[CmdletBinding()]
param(
    [string]$ProjectRef = "wzunentagaoebloccxyk",
    [string]$BackupRoot = (Join-Path $env:USERPROFILE "MAXIMUM-CORE-Backups")
)

$ErrorActionPreference = "Stop"
$buckets = @(
    "crm-receipts",
    "crm-delivery-notes",
    "crm-supplier-imports",
    "crm-product-images"
)

if (-not (Get-Command supabase -ErrorAction SilentlyContinue)) {
    throw "Supabase CLI is not installed. Install it from the official Supabase CLI documentation."
}

$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmssfffZ")
$backupDir = Join-Path $BackupRoot "$stamp-storage"
if (Test-Path -LiteralPath $backupDir) {
    throw "Storage backup destination already exists; refusing to overwrite: $backupDir"
}
$storageDir = Join-Path $backupDir "storage"
$inventoryDir = Join-Path $backupDir "inventory"
New-Item -ItemType Directory -Force -Path $storageDir, $inventoryDir | Out-Null

# A failed or interrupted run remains explicitly marked incomplete.
$incompleteMarker = Join-Path $backupDir "INCOMPLETE.txt"
"Backup started; do not treat this folder as complete until COMPLETE.txt exists." |
    Set-Content -LiteralPath $incompleteMarker -Encoding UTF8

Write-Host "Storage backup destination: $backupDir"
Write-Host "Target project: $ProjectRef"
Write-Warning "Storage may contain customer documents and personal data. Use only encrypted, access-restricted storage."
Write-Warning "This script copies object bytes and records a CLI inventory. Bucket configuration and storage.objects metadata must also be exported separately."

$bucketManifest = @()
foreach ($bucket in $buckets) {
    $source = "ss:///$bucket"
    $destination = Join-Path $storageDir $bucket
    $inventoryFile = Join-Path $inventoryDir "$bucket.txt"
    New-Item -ItemType Directory -Force -Path $destination | Out-Null

    Write-Host "Listing $bucket..."
    $listArgs = @("storage", "ls", $source, "--recursive", "--remote=$ProjectRef", "--experimental")
    $inventory = & supabase @listArgs 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Storage inventory failed for $bucket (exit code $LASTEXITCODE). Stop; backup is incomplete."
    }
    $inventory | Set-Content -LiteralPath $inventoryFile -Encoding UTF8
    $inventoryLines = @($inventory | Where-Object { -not [string]::IsNullOrWhiteSpace([string]$_) })

    Write-Host "Downloading $bucket..."
    $copyArgs = @("storage", "cp", "-r", $source, $destination, "--remote=$ProjectRef", "--experimental")
    & supabase @copyArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Storage copy failed for $bucket (exit code $LASTEXITCODE). Stop; backup is incomplete."
    }

    $files = @(Get-ChildItem -LiteralPath $destination -File -Recurse)
    $totalBytes = ($files | Measure-Object -Property Length -Sum).Sum
    if ($null -eq $totalBytes) { $totalBytes = 0 }

    $hashes = @($files | ForEach-Object {
        $relative = $_.FullName.Substring($destination.Length).TrimStart([IO.Path]::DirectorySeparatorChar)
        [pscustomobject]@{
            path = $relative
            bytes = $_.Length
            sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash
        }
    })
    $checksumFile = Join-Path $inventoryDir "$bucket-sha256.csv"
    if ($hashes.Count -gt 0) {
        $hashes | Export-Csv -LiteralPath $checksumFile -NoTypeInformation -Encoding UTF8
    } else {
        "path,bytes,sha256" | Set-Content -LiteralPath $checksumFile -Encoding UTF8
    }

    $bucketManifest += [ordered]@{
        bucket = $bucket
        remote_inventory_nonempty_line_count = $inventoryLines.Count
        local_file_count = $files.Count
        local_total_bytes = [long]$totalBytes
        inventory_file = "inventory/$bucket.txt"
        checksum_file = "inventory/$bucket-sha256.csv"
        verification = "MANUAL_REQUIRED — compare the CLI inventory paths with local relative paths; line count is diagnostic only and is not assumed to equal object count"
    }
}

$manifest = [ordered]@{
    project_ref = $ProjectRef
    generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    supabase_cli_version = ((& supabase --version 2>&1) | Out-String).Trim()
    bucket_exports = $bucketManifest
    bucket_metadata = "NOT EXPORTED — separately export storage.buckets and storage.objects metadata using a documented, protected process"
    restore_test = "NOT RUN"
    overall_verification = "INCOMPLETE UNTIL REMOTE INVENTORIES ARE MANUALLY COMPARED WITH LOCAL PATHS AND COUNTS"
}

$manifestPath = Join-Path $backupDir "manifest.json"
$manifest | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $manifestPath -Encoding UTF8

# Re-read the manifest and ensure every bucket has a checksum inventory before marking this run complete.
$verifiedManifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
if (@($verifiedManifest.bucket_exports).Count -ne $buckets.Count) {
    throw "Manifest does not contain all expected buckets; backup remains incomplete."
}
foreach ($bucket in $buckets) {
    $checksum = Join-Path $inventoryDir "$bucket-sha256.csv"
    $inventoryPath = Join-Path $inventoryDir "$bucket.txt"
    if (-not (Test-Path -LiteralPath $checksum) -or -not (Test-Path -LiteralPath $inventoryPath)) {
        throw "Missing inventory/checksum output for $bucket; backup remains incomplete."
    }
}

Remove-Item -LiteralPath $incompleteMarker -Force
@(
    "Storage objects were copied for all configured buckets."
    "This marker does NOT mean remote inventory reconciliation, Storage metadata export, or restore testing has passed."
    "Review manifest.json and manually compare each remote inventory with local relative paths and counts."
) | Set-Content -LiteralPath (Join-Path $backupDir "COMPLETE.txt") -Encoding UTF8

Write-Host "Storage object copy finished for all configured buckets."
Write-Warning "Do not call this a verified complete backup until remote inventories and local paths/counts are reconciled and Storage metadata is exported."
Write-Host "Storage backup folder: $backupDir"
