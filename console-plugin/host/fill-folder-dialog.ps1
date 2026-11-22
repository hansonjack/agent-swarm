# 填写并确认 Windows「选择文件夹」对话框（不依赖 UIA，纯 Win32 消息）。
#
# 为什么不用 uiautomation：Electron 的 dialog.showOpenDialog 打开的是 Shell 的
# Common Item Dialog；当宿主主进程处于模态等待时，UIA 查询会拿不到这个窗口，
# 但 Win32 的 EnumWindows 一定能看到它。所以这里用 EnumWindows + SetWindowText + BM_CLICK。
#
# usage:
#   powershell -NoProfile -File fill-folder-dialog.ps1 -Path "D:\agentswarm" [-OutFile out.json] [-Pid 1234]
# 输出（写入 -OutFile，UTF-8 无 BOM；同时打印到 stdout）：
#   {"ok":true,"dialogs":1,"filled":1,"confirmed":1,"details":[...]}
param(
  [Parameter(Mandatory = $true)][string]$Path,
  [string]$OutFile = '',
  [string]$ProcessId = '',
  [string]$Titles = '浏览文件夹|选择文件夹|选择目录|选择工作目录|工作目录|Select Folder|Browse For Folder|Open|打开',
  [string]$ConfirmNames = '选择文件夹|选择|确定|打开|Select Folder|Select|OK|Open',
  [int]$TimeoutSeconds = 10
)

$ErrorActionPreference = 'Stop'

Add-Type @'
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public class FolderDialogWin32 {
  public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr parent, EnumProc cb, IntPtr lParam);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr hWnd, StringBuilder sb, int max);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr SendMessageW(IntPtr hWnd, uint msg, IntPtr wParam, string lParam);
  [DllImport("user32.dll")] public static extern IntPtr SendMessageW(IntPtr hWnd, uint msg, IntPtr wParam, IntPtr lParam);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsWindowEnabled(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int cmd);
  [DllImport("user32.dll")] public static extern IntPtr GetParent(IntPtr hWnd);

  public const uint WM_SETTEXT = 0x000C;
  public const uint BM_CLICK = 0x00F5;

  public static string Text(IntPtr h) {
    var sb = new StringBuilder(512); GetWindowTextW(h, sb, 512); return sb.ToString();
  }
  public static string Cls(IntPtr h) {
    var sb = new StringBuilder(256); GetClassName(h, sb, 256); return sb.ToString();
  }
  public static List<IntPtr> Tops(uint wantPid) {
    var list = new List<IntPtr>();
    EnumWindows((h, l) => {
      uint pid; GetWindowThreadProcessId(h, out pid);
      if (wantPid != 0 && pid != wantPid) return true;
      list.Add(h);
      return true;
    }, IntPtr.Zero);
    return list;
  }
  public static List<IntPtr> Kids(IntPtr parent) {
    var list = new List<IntPtr>();
    EnumChildWindows(parent, (h, l) => { list.Add(h); return true; }, IntPtr.Zero);
    return list;
  }
  public static void Click(IntPtr h) {
    SendMessageW(h, 0x00F5, IntPtr.Zero, IntPtr.Zero);            // BM_CLICK
    SendMessageW(h, 0x0100, (IntPtr)0x0020, IntPtr.Zero);         // WM_KEYDOWN space (fallback)
    SendMessageW(h, 0x0101, (IntPtr)0x0020, IntPtr.Zero);
  }
}
'@

function Write-Result([hashtable]$Payload) {
  $json = ConvertTo-Json -InputObject $Payload -Compress -Depth 5
  if ($OutFile) { [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding($false))) }
  Write-Output $json
}

$wantPid = 0
if ($ProcessId -and $ProcessId.Trim()) { $wantPid = [uint32]$ProcessId.Trim() }
$titleList = ($Titles -split '\|') | ForEach-Object { $_.Trim() } | Where-Object { $_ }
$confirmList = ($ConfirmNames -split '\|') | ForEach-Object { $_.Trim() } | Where-Object { $_ }

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
$dialogs = @()
while ((Get-Date) -lt $deadline) {
  $dialogs = @()
  foreach ($hwnd in [FolderDialogWin32]::Tops($wantPid)) {
    if (-not [FolderDialogWin32]::IsWindowVisible($hwnd)) { continue }
    if ([FolderDialogWin32]::Cls($hwnd) -ne '#32770') { continue }
    $text = [FolderDialogWin32]::Text($hwnd)
    # 标题用「包含」匹配而非全等：WorkBuddy/Electron 的文件夹对话框标题常带后缀或自定义
    # （如「选择工作目录」），全等匹配会 DIALOG_NOT_FOUND。仍是 #32770 + 可见 + 刚弹出，安全。
    $matched = $false
    foreach ($t in $titleList) { if ($text -and $text.Contains($t)) { $matched = $true; break } }
    if (-not $matched) { continue }
    $dialogs += $hwnd
  }
  if ($dialogs.Count -gt 0) { break }
  Start-Sleep -Milliseconds 250
}

if ($dialogs.Count -eq 0) {
  Write-Result @{ ok = $false; reason = 'DIALOG_NOT_FOUND'; dialogs = 0; pid = $wantPid }
  exit 3
}

$details = @()
$filledCount = 0
$confirmedCount = 0

foreach ($hwnd in $dialogs) {
  [void][FolderDialogWin32]::ShowWindow($hwnd, 9)   # SW_RESTORE
  [void][FolderDialogWin32]::SetForegroundWindow($hwnd)
  Start-Sleep -Milliseconds 200

  $kids = [FolderDialogWin32]::Kids($hwnd)
  $edits = @()
  $buttons = @()
  foreach ($kid in $kids) {
    $cls = [FolderDialogWin32]::Cls($kid)
    if ($cls -eq 'Edit') { $edits += $kid }
    if ($cls -eq 'Button') { $buttons += $kid }
  }

  $filled = $false
  # 现代 Common Item Dialog 里「文件夹:」编辑框通常是最靠下、最宽的那个 Edit。
  foreach ($edit in $edits) {
    try {
      [void][FolderDialogWin32]::SendMessageW($edit, [FolderDialogWin32]::WM_SETTEXT, [IntPtr]::Zero, $Path)
      $filled = $true
    } catch { }
  }
  if ($filled) { $filledCount += 1 }
  Start-Sleep -Milliseconds 300

  $confirmed = $null
  foreach ($name in $confirmList) {
    foreach ($button in $buttons) {
      if ([FolderDialogWin32]::Text($button) -ne $name) { continue }
      if (-not [FolderDialogWin32]::IsWindowEnabled($button)) { continue }
      [FolderDialogWin32]::Click($button)
      $confirmed = $name
      break
    }
    if ($confirmed) { break }
  }
  if ($confirmed) { $confirmedCount += 1 }
  $details += @{ hwnd = [int64]$hwnd; edits = $edits.Count; buttons = $buttons.Count; filled = $filled; confirmed = $confirmed }
  Start-Sleep -Milliseconds 400
}

$ok = ($filledCount -gt 0 -and $confirmedCount -gt 0)
Write-Result @{ ok = $ok; dialogs = $dialogs.Count; filled = $filledCount; confirmed = $confirmedCount; path = $Path; details = $details }
if (-not $ok) { exit 5 }
