param(
    [string]$Hwnd = "",
    [string]$HwndFile = "",
    [string]$ContactFile = "",
    [string]$MessageFile = "",
    [string]$Rect = "60,60,1040,820"
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WxQ {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern void mouse_event(uint f, int dx, int dy, uint d, IntPtr i);
  [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint f, IntPtr extra);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  public static void Click(int x, int y) {
    SetCursorPos(x, y);
    mouse_event(0x02, 0, 0, 0, IntPtr.Zero);
    System.Threading.Thread.Sleep(45);
    mouse_event(0x04, 0, 0, 0, IntPtr.Zero);
  }
  public static void Tap(byte vk) { keybd_event(vk, 0, 0, IntPtr.Zero); keybd_event(vk, 0, 2, IntPtr.Zero); }
  public static void Combo(byte mod, byte vk) {
    keybd_event(mod, 0, 0, IntPtr.Zero);
    System.Threading.Thread.Sleep(25);
    Tap(vk);
    System.Threading.Thread.Sleep(25);
    keybd_event(mod, 0, 2, IntPtr.Zero);
  }
  public static void Alt() { keybd_event(0x12, 0, 0, IntPtr.Zero); keybd_event(0x12, 0, 2, IntPtr.Zero); }
}
"@

if ([string]::IsNullOrWhiteSpace($Hwnd) -and $HwndFile -and (Test-Path -LiteralPath $HwndFile)) {
    $Hwnd = (Get-Content -LiteralPath $HwndFile -Raw -Encoding UTF8).Trim()
}
if (-not $ContactFile -or -not (Test-Path -LiteralPath $ContactFile)) { Write-Output "NO_CONTACT"; exit 4 }
if (-not $MessageFile -or -not (Test-Path -LiteralPath $MessageFile)) { Write-Output "NO_MESSAGE"; exit 5 }
$contact = (Get-Content -LiteralPath $ContactFile -Raw -Encoding UTF8).Trim()
$message = (Get-Content -LiteralPath $MessageFile -Raw -Encoding UTF8).Trim()
if (-not $contact) { Write-Output "EMPTY_CONTACT"; exit 6 }

$parts = $Rect.Split(',')
$rx = [int]$parts[0]; $ry = [int]$parts[1]; $rw = [int]$parts[2]; $rh = [int]$parts[3]

$h = [IntPtr]::Zero
if ($Hwnd -match '^\d+$') { $h = [IntPtr][int64]$Hwnd }
if ($h -eq [IntPtr]::Zero) { Write-Output "NO_HWND"; exit 3 }

# 固定窗口几何，坐标才算得准
[WxQ]::SetWindowPos($h, [IntPtr]::Zero, $rx, $ry, $rw, $rh, 0x0040) | Out-Null
Start-Sleep -Milliseconds 300
[WxQ]::Alt()
[WxQ]::BringWindowToTop($h) | Out-Null
[WxQ]::SetForegroundWindow($h) | Out-Null
Start-Sleep -Milliseconds 500
if ([WxQ]::GetForegroundWindow() -ne $h) {
    [WxQ]::SetForegroundWindow($h) | Out-Null
    Start-Sleep -Milliseconds 400
}
if ([WxQ]::GetForegroundWindow() -ne $h) { Write-Output "NOT_FOREGROUND"; exit 7 }

$uia = Join-Path $PSScriptRoot "uia.ps1"
$tabX = $rx + [int]($rw * 0.029)
$searchX = $rx + [int]($rw * 0.183)
$searchY = $ry + [int]($rh * 0.0707)

function Open-Chat([double]$tabRatio) {
    # tabRatio：左边栏按钮的纵向比例（微信 0.117 / 通讯录 0.176）
    [WxQ]::Click($script:tabX, ($script:ry + [int]($script:rh * $tabRatio)))
    Start-Sleep -Milliseconds 800
    [WxQ]::Click($script:searchX, $script:searchY)
    Start-Sleep -Milliseconds 350
    [WxQ]::Combo(0x11, 0x41)
    Start-Sleep -Milliseconds 120
    [WxQ]::Tap(0x2E)
    Start-Sleep -Milliseconds 150
    Set-Clipboard -Value $script:contact
    Start-Sleep -Milliseconds 150
    [WxQ]::Combo(0x11, 0x56)
    Start-Sleep -Milliseconds 1300
    [WxQ]::Tap(0x0D)
    Start-Sleep -Milliseconds 1800
    $chk = & powershell -NoProfile -ExecutionPolicy Bypass -File $script:uia verify -WindowFile ([string]$script:h) -NameFile $script:ContactFile 2>$null
    return [string]$chk
}

# 先在通讯录里搜（好友、企业联系人），没有再回聊天列表搜（群聊只在那儿）
$chk = Open-Chat 0.176
if (-not ($chk -match '^IN_CHAT')) {
    $chk = Open-Chat 0.117
    if (-not ($chk -match '^IN_CHAT')) {
        Write-Output ("NOT_IN_CHAT|" + $contact)
        exit 8
    }
}

# 输入框：对话区中下部
[WxQ]::Click(($rx + [int]($rw * 0.52)), ($ry + [int]($rh * 0.840)))
Start-Sleep -Milliseconds 400
Set-Clipboard -Value $message
Start-Sleep -Milliseconds 150
[WxQ]::Combo(0x11, 0x56)
Start-Sleep -Milliseconds 900
[WxQ]::Tap(0x0D)
Start-Sleep -Milliseconds 1000

Write-Output ("OK|" + $contact)
