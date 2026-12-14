# win.ps1 —— 窗口操作：列窗口 / 切到前台 / 最小化
# 用法：
#   win.ps1 list            
#   win.ps1 focus 微信       
#   win.ps1 minimize 微信
param(
    [Parameter(Mandatory = $true)][string]$Action,
    [string]$Title = "",
    [string]$TitleFile = ""
)

Add-Type -AssemblyName System.Windows.Forms | Out-Null

# 中文关键字走文件，避免命令行编码把字吃掉
if (-not [string]::IsNullOrWhiteSpace($TitleFile) -and (Test-Path -LiteralPath $TitleFile)) {
    $Title = (Get-Content -LiteralPath $TitleFile -Raw -Encoding UTF8).Trim()
}

if (-not ("Win32Api" -as [type])) {
    Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public class Win32Api {
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr p);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr h, StringBuilder sb, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextLengthW(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a, uint b, bool f);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll")] public static extern void SwitchToThisWindow(IntPtr h, bool altTab);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int attr, out int val, int size);
    public static bool Cloaked(IntPtr h) {
        int v = 0;
        try { if (DwmGetWindowAttribute(h, 14, out v, 4) != 0) return false; } catch { return false; }
        return v != 0;
    }


    [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }

    public static IntPtr LargestByTitle(string kw) {
        IntPtr best = IntPtr.Zero;
        long bestArea = 0;
        foreach (IntPtr h in All()) {
            if (!IsWindowVisible(h) || Cloaked(h)) continue;
            string t = TitleOf(h);
            if (t.IndexOf(kw, StringComparison.OrdinalIgnoreCase) < 0) continue;
            RECT r;
            if (!GetWindowRect(h, out r)) continue;
            long area = (long)(r.Right - r.Left) * (r.Bottom - r.Top);
            if (area > bestArea) { bestArea = area; best = h; }
        }
        return best;
    }

    public static List<IntPtr> All() {
        List<IntPtr> list = new List<IntPtr>();
        EnumWindows(delegate (IntPtr h, IntPtr p) { list.Add(h); return true; }, IntPtr.Zero);
        return list;
    }

    public static string TitleOf(IntPtr h) {
        int n = GetWindowTextLengthW(h);
        if (n <= 0) return "";
        StringBuilder sb = new StringBuilder(n + 2);
        GetWindowTextW(h, sb, sb.Capacity);
        return sb.ToString();
    }

    public static List<IntPtr> Windows() {
        List<IntPtr> list = new List<IntPtr>();
        EnumWindows(delegate (IntPtr h, IntPtr p) {
            if (IsWindowVisible(h) && TitleOf(h).Length > 0) list.Add(h);
            return true;
        }, IntPtr.Zero);
        return list;
    }

    public static IntPtr Find(string keyword) {
        IntPtr best = IntPtr.Zero;
        foreach (IntPtr h in Windows()) {
            string t = TitleOf(h);
            if (t.IndexOf(keyword, StringComparison.OrdinalIgnoreCase) >= 0) {
                best = h;
                break;
            }
        }
        return best;
    }

    public static bool ForceForeground(IntPtr h) {
        if (h == IntPtr.Zero) return false;
        uint pid;
        uint target = GetWindowThreadProcessId(h, out pid);
        uint me = GetCurrentThreadId();
        bool attached = false;
        if (target != me) attached = AttachThreadInput(me, target, true);
        if (IsIconic(h)) ShowWindow(h, 9);
        ShowWindow(h, 5);
        // 前台锁：先假按一下 Alt，系统才允许抢焦点
        keybd_event(0x12, 0, 0, UIntPtr.Zero);
        keybd_event(0x12, 0, 2, UIntPtr.Zero);
        BringWindowToTop(h);
        bool ok = SetForegroundWindow(h);
        if (!ok) {
            SwitchToThisWindow(h, true);
            ok = SetForegroundWindow(h);
        }
        for (int i = 0; i < 6; i++) {
            if (GetForegroundWindow() == h) break;
            SwitchToThisWindow(h, true);
            SetForegroundWindow(h);
            System.Threading.Thread.Sleep(120);
        }
        if (attached) AttachThreadInput(me, target, false);
        System.Threading.Thread.Sleep(150);
        return GetForegroundWindow() == h;
    }
}
"@
}

switch ($Action) {
    "close" {
        # 关掉标题含关键字的窗口（搜一搜这种弹出的网页窗特别烦）
        $n = 0
        foreach ($h in [Win32Api]::All()) {
            $t = [Win32Api]::TitleOf($h)
            if ($t -and $t.Contains($Title)) {
                [Win32Api]::PostMessage($h, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
                $n++
            }
        }
        Write-Output ("CLOSED|" + $n)
    }
    "list" {
        foreach ($h in [Win32Api]::Windows()) {
            $t = [Win32Api]::TitleOf($h)
            if ($t.Length -gt 90) { $t = $t.Substring(0, 90) + "…" }
            Write-Output $t
        }
    }
    "focus" {
        if ([string]::IsNullOrWhiteSpace($Title)) { Write-Output "NO_TITLE"; exit 2 }
        $h = [Win32Api]::LargestByTitle($Title)
        if ($h -eq [IntPtr]::Zero) { Write-Output "NOT_FOUND"; exit 3 }
        $ok = [Win32Api]::ForceForeground($h)
        if (-not $ok -or [Win32Api]::GetForegroundWindow() -ne $h) {
            # 前台锁抢不动就换 AppActivate：按进程 id 激活，通常能过
            $procId = 0
            [Win32Api]::GetWindowThreadProcessId($h, [ref]$procId) | Out-Null
            try {
                $ws = New-Object -ComObject WScript.Shell
                $ws.AppActivate($procId) | Out-Null
                Start-Sleep -Milliseconds 350
            } catch { }
        }
        $now = [Win32Api]::TitleOf([Win32Api]::GetForegroundWindow())
        $front = ([Win32Api]::GetForegroundWindow() -eq $h)
        Write-Output ("OK|" + $front + "|" + $now)
    }
    "fit" {
        # 窗口跑到屏幕外面就搬回来，搬完再抢前台
        if ([string]::IsNullOrWhiteSpace($Title)) { Write-Output "NO_TITLE"; exit 2 }
        $h = [Win32Api]::LargestByTitle($Title)
        if ($h -eq [IntPtr]::Zero) { Write-Output "NOT_FOUND"; exit 3 }
        $r = New-Object Win32Api+RECT
        [Win32Api]::GetWindowRect($h, [ref]$r) | Out-Null
        $w = $r.Right - $r.Left
        $hh = $r.Bottom - $r.Top
        $scr = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
        $off = ($r.Left -lt 0) -or ($r.Top -lt 0) -or ($r.Right -gt $scr.Right) -or ($r.Bottom -gt $scr.Bottom)
        $moved = $false
        if ($off) {
            $x = [Math]::Max(40, [int](($scr.Width - $w) / 2))
            $y = [Math]::Max(40, [int](($scr.Height - $hh) / 2))
            [Win32Api]::SetWindowPos($h, [IntPtr]::Zero, $x, $y, $w, $hh, 0x0040) | Out-Null
            $moved = $true
            Start-Sleep -Milliseconds 250
        }
        [Win32Api]::ForceForeground($h) | Out-Null
        Write-Output ("OK|moved=" + $moved + "|" + $r.Left + "," + $r.Top + " " + $w + "x" + $hh)
    }
    "rect" {
        if ([string]::IsNullOrWhiteSpace($Title)) { Write-Output "NO_TITLE"; exit 2 }
        $h = [Win32Api]::LargestByTitle($Title)
        if ($h -eq [IntPtr]::Zero) { Write-Output "NOT_FOUND"; exit 3 }
        $r = New-Object Win32Api+RECT
        [Win32Api]::GetWindowRect($h, [ref]$r) | Out-Null
        Write-Output ("{0},{1},{2},{3}" -f $r.Left, $r.Top, ($r.Right - $r.Left), ($r.Bottom - $r.Top))
    }
    "which" {
        # 列出所有标题匹配的窗口：hWnd / 标题 / 矩形 / 是否可见 / 是否最小化
        if ([string]::IsNullOrWhiteSpace($Title)) { Write-Output "NO_TITLE"; exit 2 }
        foreach ($h in [Win32Api]::All()) {
            $t = [Win32Api]::TitleOf($h)
            if ($t.IndexOf($Title, [System.StringComparison]::OrdinalIgnoreCase) -lt 0) { continue }
            $r = New-Object Win32Api+RECT
            [Win32Api]::GetWindowRect($h, [ref]$r) | Out-Null
            $vis = if ([Win32Api]::IsWindowVisible($h)) { "vis" } else { "hidden" }
            $ico = if ([Win32Api]::IsIconic($h)) { "min" } else { "normal" }
            Write-Output ("{0}|{1}|{2}|{3},{4} {5}x{6}|{7}" -f $h, $t, $ico, $r.Left, $r.Top,
                ($r.Right - $r.Left), ($r.Bottom - $r.Top), $vis)
        }
    }
    "minimize" {
        if ([string]::IsNullOrWhiteSpace($Title)) { Write-Output "NO_TITLE"; exit 2 }
        $h = [Win32Api]::LargestByTitle($Title)
        if ($h -eq [IntPtr]::Zero) { Write-Output "NOT_FOUND"; exit 3 }
        [Win32Api]::ShowWindow($h, 6) | Out-Null
        Write-Output "OK"
    }
    "current" {
        Write-Output ([Win32Api]::TitleOf([Win32Api]::GetForegroundWindow()))
    }
    default { Write-Output "BAD_ACTION"; exit 2 }
}
