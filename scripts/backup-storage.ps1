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
        local_file_count = $files.Count
        local_total_bytes = [long]$totalBytes
        inventory_file = "inventory/$bucket.txt"
        checksum_file = "inventory/$bucket-sha256.csv"
    }
}

$manifest = [ordered]@{
    project_ref = $ProjectRef
    generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    supabase_cli_version = ((& supabase --version 2>&1) | Out-String).Trim()
    bucket_exports = $bucketManifest
    bucket_metadata = "NOT EXPORTED — separately export storage.buckets and storage.objects metadata from the Dashboard SQL Editor"
    restore_test = "NOT RUN"
}

$manifest | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $backupDir "manifest.json") -Encoding UTF8
Write-Host "Storage object copy completed. Compare each inventory file with its local files and verify all counts before marking the backup complete."
Write-Host "Storage backup folder: $backupDir"
