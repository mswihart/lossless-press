# Rebuild Lossless Press with fresh stories and readers' marks, then publish it.
# Run it by double-clicking rebuild.cmd. Task Scheduler runs it every two hours with -Scheduled
# (set up once with setup-schedule.cmd); that run asks nothing and writes its output to a log.
param([switch]$Scheduled)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
# Pick up programs installed since this window's parent started (e.g. Node.js), so python and npx are found.
$env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')

$Data = Join-Path $env:LOCALAPPDATA 'LosslessPress'   # outside the project folder, so it is never shared with it
$SecretsFile = Join-Path $Data 'secrets.xml'          # tokens, encrypted for this Windows account only
if ($Scheduled) {
    New-Item -ItemType Directory -Force $Data | Out-Null
    Start-Transcript -Path (Join-Path $Data 'last-run.log') | Out-Null
}

$env:LP_VOTES_URL = 'https://press.lossless-news.workers.dev/api/votes'
if (-not $env:CF_ACCOUNT_ID) { $env:CF_ACCOUNT_ID = '2cb6c25d8e01f6830f241e20aff2ca5e' }  # not a secret

function ConvertFrom-Secret($secure) {
    $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
}

# Tokens: already set in this window, else saved by setup-schedule.cmd, else asked for (hidden input).
if (Test-Path $SecretsFile) {
    $saved = Import-Clixml $SecretsFile
    foreach ($k in 'LP_EXPORT_TOKEN', 'CF_API_TOKEN') {
        if (-not (Test-Path "Env:$k") -and $saved[$k] -and $saved[$k].Length -gt 0) {
            Set-Item "Env:$k" (ConvertFrom-Secret $saved[$k])
        }
    }
}
if (-not $Scheduled) {
    if (-not $env:LP_EXPORT_TOKEN) { $env:LP_EXPORT_TOKEN = ConvertFrom-Secret (Read-Host 'Paste your EXPORT_TOKEN and press Enter' -AsSecureString) }
    if (-not $env:CF_API_TOKEN -and -not (Test-Path $SecretsFile)) {
        $env:CF_API_TOKEN = ConvertFrom-Secret (Read-Host 'Paste your Workers AI token (or just press Enter to skip tagging)' -AsSecureString)
    }
}

function Invoke-Step($label, [scriptblock]$cmd) {
    Write-Host "`n== $label ($(Get-Date -Format t)) =="
    $ErrorActionPreference = 'Continue'   # a program's warnings on stderr are not failures; its exit code is
    & $cmd 2>&1 | Out-Host
    if ($LASTEXITCODE -ne 0) { throw "$label failed (exit code $LASTEXITCODE). Nothing after it was run." }
}

try {
    if (-not $env:LP_EXPORT_TOKEN) { throw 'No EXPORT_TOKEN. Run setup-schedule.cmd again to save it.' }
    Invoke-Step 'Fetching stories and marks' { python fetch.py }
    if ($env:CF_API_TOKEN) {
        Invoke-Step 'Tagging stories'        { python tagger.py }
    } else {
        Write-Host "`n== Tagging stories: skipped (no Workers AI token) =="
    }
    Invoke-Step 'Building the page'          { python build.py }
    Remove-Item Env:CF_ACCOUNT_ID -ErrorAction SilentlyContinue  # only the tagger uses it; wrangler warns on it
    Invoke-Step 'Publishing'                 { npx.cmd wrangler deploy }
    Write-Host "`nDone at $(Get-Date -Format t): https://press.lossless-news.workers.dev"
}
finally {
    Remove-Item Env:LP_EXPORT_TOKEN, Env:CF_API_TOKEN -ErrorAction SilentlyContinue
    if ($Scheduled) { Stop-Transcript | Out-Null }
}
