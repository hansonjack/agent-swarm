# Start an isolated DSH host instance for plugin testing.
# The desktop instance (C:\Users\A\.dsh\profiles\desktop) is never touched.
$ErrorActionPreference = 'Stop'

$appRoot = 'C:\Users\A\AppData\Local\Programs\DeepSeek Harness'
$exe = Join-Path $appRoot 'DeepSeek Harness.exe'
$resources = Join-Path $appRoot 'resources'
$hostEntry = Join-Path $resources 'app.asar\dsh\node_modules\@deepseek-ai\dsh-desktop-host\lib\index.js'
$dshPkg = Join-Path $resources 'app.asar\dsh'
$runtime = Join-Path $resources 'runtime\primary-runtime'
$pnpm = Join-Path $runtime 'dependencies\pnpm\bin\pnpm.mjs'
$runtimeBin = Join-Path $resources 'runtime\bin'

$testRoot = 'D:\agentswarm\_build\dsh-test'
$profileDir = Join-Path $testRoot 'profile'
$dataDir = Join-Path $testRoot 'data'
$logDir = Join-Path $testRoot 'logs'
$logFile = Join-Path $logDir 'host.log'
$errFile = Join-Path $logDir 'host.err.log'
$pidFile = Join-Path $testRoot 'host.pid'

foreach ($dir in @($testRoot, $profileDir, $dataDir, $logDir)) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}

# Refuse to clobber a running test instance.
if (Test-Path $pidFile) {
    $oldPid = (Get-Content $pidFile -Raw).Trim()
    if ($oldPid -and (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) {
        Write-Host "test instance already running, pid=$oldPid"
        exit 0
    }
}

$env:DSH_PROFILE_DIR = $profileDir
$env:DSH_TEST_INSTANCE = '1'
$env:ELECTRON_RUN_AS_NODE = '1'

Write-Host "starting isolated DSH host"
Write-Host "  profile: $profileDir"
Write-Host "  log:     $logFile"

$hostArgs = @('--expose-internals', $hostEntry, $dshPkg, $profileDir, $runtime, $pnpm, $runtimeBin) |
    ForEach-Object { '"' + $_ + '"' }
$process = Start-Process -FilePath $exe -ArgumentList $hostArgs -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput $logFile -RedirectStandardError $errFile
$process.Id | Set-Content -Path $pidFile -Encoding UTF8
Write-Host "pid=$($process.Id), waiting for the Web GUI URL"

$url = $null
for ($i = 0; $i -lt 120; $i++) {
    Start-Sleep -Milliseconds 500
    if (Test-Path $logFile) {
        $match = Select-String -Path $logFile -Pattern 'http://127\.0\.0\.1:\d+' -AllMatches |
            ForEach-Object { $_.Matches.Value } | Select-Object -Last 1
        if ($match) { $url = $match; break }
    }
    if (-not (Get-Process -Id $process.Id -ErrorAction SilentlyContinue)) {
        Write-Host "host exited early, tail of log:"
        if (Test-Path $logFile) { Get-Content $logFile -Tail 40 }
        if (Test-Path $errFile) { Get-Content $errFile -Tail 20 }
        exit 1
    }
}

if ($url) {
    Write-Host ""
    Write-Host "test instance ready: $url"
    Write-Host "open it, then Plugins -> Add plugin -> D:\agentswarm\agent-swarm-console"
    Write-Host "desktop instance untouched"
} else {
    Write-Host "no URL found yet; check $logFile"
    exit 2
}
