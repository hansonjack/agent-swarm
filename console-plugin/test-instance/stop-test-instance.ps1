# Stop the isolated DSH test instance (never touches the desktop instance).
$ErrorActionPreference = 'Stop'
$testRoot = 'D:\agentswarm\_build\dsh-test'
$pidFile = Join-Path $testRoot 'host.pid'
if (-not (Test-Path $pidFile)) {
    Write-Host "no test instance recorded"
    exit 0
}
$targetPid = (Get-Content $pidFile -Raw).Trim()
if (-not $targetPid) {
    Write-Host "empty pid file"
    exit 0
}
$process = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
if ($process) {
    # Graceful first: the host owns its profile; force-kill only as a fallback.
    $null = $process.CloseMainWindow()
    Start-Sleep -Seconds 2
    if (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {
        Stop-Process -Id $targetPid -Force
    }
    Write-Host "stopped test instance pid $targetPid"
} else {
    Write-Host "test instance pid $targetPid is not running"
}
Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
