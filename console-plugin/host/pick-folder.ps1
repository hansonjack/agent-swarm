# 原生「选择工作目录」对话框（宿主侧）。
#
# 控制台插件不能直接调用 Electron 的 dialog 模块，所以这个脚本由宿主进程按需拉起：
#   powershell -STA -NoProfile -ExecutionPolicy Bypass -File pick-folder.ps1 -Initial <dir> -OutFile <json>
# 结果写成 UTF-8(无 BOM) JSON 文件，避免 PowerShell 控制台编码把中文路径弄坏：
#   {"ok":true,"path":"D:\\agentswarm"}  |  {"ok":false,"reason":"CANCELLED"}
param(
  [string]$Initial = '',
  [string]$Title = '选择蜂群工作目录',
  [string]$OutFile = ''
)

$ErrorActionPreference = 'Stop'

function Write-Result([hashtable]$Payload) {
  $json = ConvertTo-Json -InputObject $Payload -Compress
  if ($OutFile) {
    [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding($false)))
  }
  Write-Output $json
}

try {
  Add-Type -AssemblyName System.Windows.Forms | Out-Null
  Add-Type -AssemblyName System.Drawing | Out-Null

  $dialog = New-Object System.Windows.Forms.FolderBrowserDialog
  $dialog.Description = $Title
  $dialog.ShowNewFolderButton = $true
  if ($Initial -and (Test-Path -LiteralPath $Initial)) {
    $dialog.SelectedPath = (Resolve-Path -LiteralPath $Initial).Path
  }

  # 用一个不可见的置顶窗口当 owner，保证对话框一定浮在最上层。
  $owner = New-Object System.Windows.Forms.Form
  $owner.TopMost = $true
  $owner.ShowInTaskbar = $false
  $owner.Opacity = 0
  $owner.Width = 1
  $owner.Height = 1
  $owner.StartPosition = [System.Windows.Forms.FormStartPosition]::Manual
  $owner.Location = New-Object System.Drawing.Point(-4000, -4000)
  $owner.Show()
  $owner.Activate()

  $result = $dialog.ShowDialog($owner)
  $owner.Close()

  if ($result -eq [System.Windows.Forms.DialogResult]::OK -and $dialog.SelectedPath) {
    Write-Result @{ ok = $true; path = $dialog.SelectedPath }
  } else {
    Write-Result @{ ok = $false; reason = 'CANCELLED' }
  }
} catch {
  Write-Result @{ ok = $false; reason = 'DIALOG_FAILED'; message = $_.Exception.Message }
  exit 1
}
