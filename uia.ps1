# uia.ps1 —— 用 UI Automation 找控件 / 点控件
#   uia.ps1 find  -Window 微信 -Name 进入微信
#   uia.ps1 click -Window 微信 -Name 进入微信
# 中文用 -NameFile / -WindowFile 传（UTF-8 文件），避免命令行把字吃掉。
# 只在目标窗口里找，不做全桌面遍历——全桌面枚举几千个元素会把超时吃满。
param(
    [Parameter(Mandatory = $true)][string]$Action,
    [string]$Name = "",
    [string]$Window = "",
    [string]$NameFile = "",
    [string]$WindowFile = "",
    [int]$Index = 1
)

Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
if ([string]::IsNullOrWhiteSpace($Name) -and -not [string]::IsNullOrWhiteSpace($NameFile) -and (Test-Path -LiteralPath $NameFile)) {
    $Name = (Get-Content -LiteralPath $NameFile -Raw -Encoding UTF8).Trim()
}
if ([string]::IsNullOrWhiteSpace($Window) -and -not [string]::IsNullOrWhiteSpace($WindowFile) -and (Test-Path -LiteralPath $WindowFile)) {
    $Window = (Get-Content -LiteralPath $WindowFile -Raw -Encoding UTF8).Trim()
}

Add-Type -AssemblyName UIAutomationClient | Out-Null
Add-Type -AssemblyName UIAutomationTypes | Out-Null

if (-not ("UiaWin32" -as [type])) {
    Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
using System.Collections.Generic;
public class UiaWin32 {
    public delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr p);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern int GetWindowTextLengthW(IntPtr h);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr h, StringBuilder sb, int n);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr h, int attr, out int val, int size);
    public static bool Cloaked(IntPtr h) {
        int v = 0;
        try { if (DwmGetWindowAttribute(h, 14, out v, 4) != 0) return false; } catch { return false; }
        return v != 0;
    }

    [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    public static void KeyDown(byte vk) { keybd_event(vk, 0, 0, UIntPtr.Zero); }
    public static void KeyUp(byte vk) { keybd_event(vk, 0, 2, UIntPtr.Zero); }
    public static void Tap(byte vk) {
        System.Threading.Thread.Sleep(40);
        KeyDown(vk); System.Threading.Thread.Sleep(50); KeyUp(vk);
    }
    public static void Combo(byte mod, byte vk) {
        KeyDown(mod); System.Threading.Thread.Sleep(40);
        KeyDown(vk); System.Threading.Thread.Sleep(50);
        KeyUp(vk); System.Threading.Thread.Sleep(30);
        KeyUp(mod);
    }
    public static void Click(int x, int y) {
        SetCursorPos(x, y);
        System.Threading.Thread.Sleep(60);
        mouse_event(0x0002, 0, 0, 0, UIntPtr.Zero);
        System.Threading.Thread.Sleep(30);
        mouse_event(0x0004, 0, 0, 0, UIntPtr.Zero);
    }
    public static string TitleOf(IntPtr h) {
        int n = GetWindowTextLengthW(h);
        if (n <= 0) return "";
        StringBuilder sb = new StringBuilder(n + 2);
        GetWindowTextW(h, sb, sb.Capacity);
        return sb.ToString();
    }

    public static List<IntPtr> AllByTitle(string kw) {
        List<IntPtr> hits = new List<IntPtr>();
        List<IntPtr> all = new List<IntPtr>();
        EnumWindows(delegate (IntPtr h, IntPtr p) { all.Add(h); return true; }, IntPtr.Zero);
        foreach (IntPtr h in all) {
            if (!IsWindowVisible(h) || Cloaked(h)) continue;
            int n = GetWindowTextLengthW(h);
            if (n <= 0) continue;
            StringBuilder sb = new StringBuilder(n + 2);
            GetWindowTextW(h, sb, sb.Capacity);
            if (sb.ToString().IndexOf(kw, StringComparison.OrdinalIgnoreCase) >= 0) hits.Add(h);
        }
        return hits;
    }

    public static IntPtr FindWindow(string kw) {
        // 同一标题可能有多个窗口（微信有主窗/迷你窗），取面积最大的那个
        IntPtr best = IntPtr.Zero;
        long bestArea = 0;
        List<IntPtr> all = new List<IntPtr>();
        EnumWindows(delegate (IntPtr h, IntPtr p) { all.Add(h); return true; }, IntPtr.Zero);
        foreach (IntPtr h in all) {
            if (!IsWindowVisible(h) || Cloaked(h)) continue;
            int n = GetWindowTextLengthW(h);
            if (n <= 0) continue;
            StringBuilder sb = new StringBuilder(n + 2);
            GetWindowTextW(h, sb, sb.Capacity);
            if (sb.ToString().IndexOf(kw, StringComparison.OrdinalIgnoreCase) < 0) continue;
            RECT r;
            if (!GetWindowRect(h, out r)) continue;
            long area = (long)(r.Right - r.Left) * (r.Bottom - r.Top);
            if (area > bestArea) { bestArea = area; best = h; }
        }
        return best;
    }
}
"@
}

$scope = $null
if ([string]::IsNullOrWhiteSpace($Window)) {
    # 不给窗口就在整个桌面上找
    $scope = [System.Windows.Automation.AutomationElement]::RootElement
} elseif ($Window -match '^\d+$') {
    # 纯数字＝窗口句柄，直接用，不猜
    $scope = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][int64]$Window)
} else {
    # 同名窗口可能有多个（主窗、搜一搜网页窗、迷你窗）
    # 先全部搬回屏幕（出屏窗口的 UIA 子树常常是空的），再按「有没有下半部输入框」打分
    $cands = [UiaWin32]::AllByTitle($Window)
    $scr = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    foreach ($h in $cands) {
        $cr = New-Object UiaWin32+RECT
        if (-not [UiaWin32]::GetWindowRect($h, [ref]$cr)) { continue }
        $cw = $cr.Right - $cr.Left; $chh = $cr.Bottom - $cr.Top
        if ($cw -le 0 -or $chh -le 0) { continue }
        if ($cr.Left -lt 0 -or $cr.Top -lt 0 -or $cr.Right -gt $scr.Right -or $cr.Bottom -gt $scr.Bottom) {
            $nx = [Math]::Max(40, [int](($scr.Width - $cw) / 2))
            $ny = [Math]::Max(40, [int](($scr.Height - $chh) / 2))
            [UiaWin32]::SetWindowPos($h, [IntPtr]::Zero, $nx, $ny, $cw, $chh, 0x0040) | Out-Null
            Start-Sleep -Milliseconds 180
        }
    }
    $best = $null
    $bestScore = -1
    foreach ($h in $cands) {
        $el = [System.Windows.Automation.AutomationElement]::FromHandle($h)
        if ($null -eq $el) { continue }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $edits = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        $wr = $el.Current.BoundingRectangle
        $score = 0
        foreach ($e in $edits) {
            $r = $e.Current.BoundingRectangle
            if ($r.Width -le 0) { continue }
            $score++
            if ($r.Y -gt ($wr.Y + $wr.Height * 0.55)) { $score += 3 }
        }
        if ($score -gt $bestScore) { $bestScore = $score; $best = $el }
    }
    $scope = $best
}


switch ($Action) {
    "verify" {
        # 核对「现在真的在跟 Name 聊天」：微信把聊天区画在自绘 Surface 里，
        # 但消息输入框是个 Edit，而且它的名字就是当前会话名——这是最可靠的信号
        if ($null -eq $scope) { Write-Output "WINDOW_NOT_FOUND"; exit 3 }
        $wr = $scope.Current.BoundingRectangle
        $cond = New-Object System.Windows.Automation.AndCondition(
            (New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::NameProperty, $Name)),
            (New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::Edit)))
        $hits = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        foreach ($h in $hits) {
            $r = $h.Current.BoundingRectangle
            if ($r.Width -le 0) { continue }
            if ($r.Y -lt ($wr.Y + $wr.Height * 0.5)) { continue }
            Write-Output ("IN_CHAT|" + $Name)
            exit 0
        }
        Write-Output ("NOT_IN_CHAT|" + $Name)
        exit 9
    }
    "pick" {
        # 找「含某个元素」的那个同名窗口，返回它的句柄（微信有主窗/搜一搜窗/迷你窗）
        $marker = $Name
        $found = ""
        foreach ($h in [UiaWin32]::AllByTitle($Window)) {
            $el = [System.Windows.Automation.AutomationElement]::FromHandle($h)
            if ($null -eq $el) { continue }
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::NameProperty, $marker)
            $hit = $el.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
            if ($null -ne $hit) {
                $r = $el.Current.BoundingRectangle
                if ($r.Width -lt 300) { continue }
                $found = [string]$h
                break
            }
        }
        if ($found) { Write-Output $found } else { Write-Output "NOT_FOUND"; exit 3 }
    }
    "scopeinfo" {
        $cands = [UiaWin32]::AllByTitle($Window)
        foreach ($h in $cands) {
            $el = [System.Windows.Automation.AutomationElement]::FromHandle($h)
            if ($null -eq $el) { Write-Output ("{0}|NULL" -f $h); continue }
            $wr = $el.Current.BoundingRectangle
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                [System.Windows.Automation.ControlType]::Edit)
            $edits = $el.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
            $n = 0; $bot = 0; $names = @()
            foreach ($e in $edits) {
                $r = $e.Current.BoundingRectangle
                if ($r.Width -le 0) { continue }
                $n++
                if ($r.Y -gt ($wr.Y + $wr.Height * 0.55)) { $bot++ }
                $names += ("[" + $e.Current.Name + "] " + [int]$r.X + "," + [int]$r.Y)
            }
            Write-Output ("{0}|{1},{2} {3}x{4}|edits={5} bottom={6}|{7}" -f $h, [int]$wr.X, [int]$wr.Y, [int]$wr.Width, [int]$wr.Height, $n, $bot, ($names -join " ; "))
        }
    }
    "key" {
        # 真键盘事件（keybd_event），比 SendKeys 靠谱：微信 4 不吃 SendKeys
        # Name 写键名：enter / esc / tab / ctrl+v / ctrl+f / ctrl+a / backspace
        $k = $Name.Trim().ToLower()
        $map = @{ "enter" = 0x0D; "esc" = 0x1B; "tab" = 0x09; "backspace" = 0x08;
                  "space" = 0x20; "ctrl" = 0x11; "f" = 0x46; "v" = 0x56; "a" = 0x41; "s" = 0x53 }
        if ($k -like "ctrl+*") {
            $key = $k.Substring(5)
            if (-not $map.ContainsKey($key)) { Write-Output "BAD_KEY"; exit 2 }
            [UiaWin32]::Combo(0x11, [byte]$map[$key])
            Write-Output ("OK|combo|" + $k)
        } else {
            if (-not $map.ContainsKey($k)) { Write-Output "BAD_KEY"; exit 2 }
            [UiaWin32]::Tap([byte]$map[$k])
            Write-Output ("OK|tap|" + $k)
        }
    }
    "find" {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
if ([string]::IsNullOrWhiteSpace($Name)) { Write-Output "NO_NAME"; exit 2 }
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::NameProperty, $Name)
        $el = $scope.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
        $fuzzy = $false
        if ($null -eq $el) {
            # 精确找不到就按「包含这段字」找一遍（不区分大小写），优先非文本控件
            $fuzzy = $true
            $q = $Name.ToLower()
            $all = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
            foreach ($e in $all) {
                $n = $e.Current.Name
                if ($n -and $n.ToLower().Contains($q)) {
                    $ct = $e.Current.ControlType.ProgrammaticName
                    if ($ct -notmatch 'Text|Edit|Document|Pane') { $el = $e; break }
                }
            }
            if ($null -eq $el) {
                foreach ($e in $all) {
                    $n = $e.Current.Name
                    if ($n -and $n.ToLower().Contains($q)) { $el = $e; break }
                }
            }
        }
        if ($null -eq $el) { Write-Output "NOT_FOUND"; exit 4 }
        $r = $el.Current.BoundingRectangle
        Write-Output ("FOUND|{0}|{1}|{2},{3}|{4}x{5}" -f $el.Current.Name,
            $el.Current.ControlType.ProgrammaticName, [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
    }
    "click" {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
if ([string]::IsNullOrWhiteSpace($Name)) { Write-Output "NO_NAME"; exit 2 }
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::NameProperty, $Name)
        $el = $scope.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
        $fuzzy = $false
        if ($null -eq $el) {
            # 精确找不到就按「包含这段字」找一遍（不区分大小写），优先非文本控件
            $fuzzy = $true
            $q = $Name.ToLower()
            $all = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
            foreach ($e in $all) {
                $n = $e.Current.Name
                if ($n -and $n.ToLower().Contains($q)) {
                    $ct = $e.Current.ControlType.ProgrammaticName
                    if ($ct -notmatch 'Text|Edit|Document|Pane') { $el = $e; break }
                }
            }
            if ($null -eq $el) {
                foreach ($e in $all) {
                    $n = $e.Current.Name
                    if ($n -and $n.ToLower().Contains($q)) { $el = $e; break }
                }
            }
        }
        if ($null -eq $el) { Write-Output "NOT_FOUND"; exit 4 }
        $how = ""
        try {
            $p = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
            $p.Invoke()
            $how = "invoke"
        } catch {
            $r = $el.Current.BoundingRectangle
            if ($r.Width -le 0 -or $r.Height -le 0) { Write-Output "NO_BOUNDS"; exit 5 }
            [UiaWin32]::Click([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
            $how = "mouse"
        }
        Write-Output ("OK|" + $how + $(if ($fuzzy) { "|fuzzy" } else { "" }) + "|" + $el.Current.Name)
    }
    "elements" {
        # 列出窗口里可点的控件：序号|类型|名字|x,y|宽x高
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $want = @('Button','MenuItem','ListItem','TabItem','CheckBox','RadioButton','Hyperlink','SplitButton','TreeItem','ComboBox')
        $all = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
        $i = 0
        foreach ($e in $all) {
            if ($i -ge 60) { break }
            $ctn = ($e.Current.ControlType.ProgrammaticName -replace '^ControlType\.', '')
            if ($want -notcontains $ctn) { continue }
            $n = $e.Current.Name
            if ([string]::IsNullOrWhiteSpace($n)) { continue }
            $r = $e.Current.BoundingRectangle
            if ($r.Width -le 0 -or $r.Height -le 0) { continue }
            $i++
            Write-Output ("{0}|{1}|{2}|{3},{4}|{5}x{6}" -f $i, $ctn, $n, [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
        }
        if ($i -eq 0) { Write-Output "NO_ELEMENTS" }
    }
    "dump" {
        # 打印窗口里前 40 个有名字的元素，用来摸微信的控件结构
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $count = 0
        function Walk($el, $depth) {
            if ($null -eq $el -or $script:count -ge 40 -or $depth -gt 6) { return }
            $n = $el.Current.Name
            if (-not [string]::IsNullOrWhiteSpace($n)) {
                $script:count++
                $r = $el.Current.BoundingRectangle
                Write-Output ("{0}{1} [{2}] {3},{4} {5}x{6}" -f (" " * $depth), $n,
                    $el.Current.ControlType.ProgrammaticName, [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
            }
            $c = $walker.GetFirstChild($el)
            while ($null -ne $c -and $script:count -lt 40) {
                Walk $c ($depth + 1)
                $c = $walker.GetNextSibling($c)
            }
        }
        $script:count = 0
        Walk $scope 0
    }
    "clickxy" {
        # 按屏幕绝对坐标点一下：Name 写成 "x,y"
        $parts = $Name.Split(",")
        if ($parts.Count -ne 2) { Write-Output "BAD_XY"; exit 2 }
        $x = 0; $y = 0
        if (-not [int]::TryParse($parts[0].Trim(), [ref]$x)) { Write-Output "BAD_X"; exit 2 }
        if (-not [int]::TryParse($parts[1].Trim(), [ref]$y)) { Write-Output "BAD_Y"; exit 2 }
        [UiaWin32]::Click($x, $y)
        Write-Output ("OK|clickxy|" + $x + "," + $y)
    }
    "edits" {
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $list = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        if ($list.Count -eq 0) { Write-Output "NOT_FOUND"; exit 4 }
        $i = 0
        foreach ($el in $list) {
            $i++
            if ($i -gt 12) { break }
            $r = $el.Current.BoundingRectangle
            Write-Output ("{0}. [{1}] {2},{3} {4}x{5}" -f $i, $el.Current.Name, [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
        }
    }
    "clickat" {
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $n = $Index
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $list = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        if ($list.Count -lt $n -or $n -lt 1) { Write-Output "NO_SUCH_EDIT"; exit 5 }
        $r = $list[$n - 1].Current.BoundingRectangle
        if ($r.Width -le 0) { Write-Output "NO_BOUNDS"; exit 6 }
        [UiaWin32]::Click([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
        Write-Output ("OK|mouse|edit" + $n)
    }
    "settext" {
        # 直接把文字塞进第 N 个输入框（ValuePattern），不靠键盘，微信搜索框很吃这个
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $n = $Index
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $list = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        if ($list.Count -lt $n -or $n -lt 1) { Write-Output "NO_SUCH_EDIT"; exit 5 }
        $el = $list[$n - 1]
        try {
            $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
            $vp.SetValue($Name)
            Write-Output ("OK|value|" + $vp.Current.Value)
        } catch {
            Write-Output ("UNSUPPORTED|" + $_.Exception.Message)
        }
    }
    "setsearch" {
        # 按名字找「搜索」输入框塞字——微信里输入框顺序会变，按序号找不稳
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $list = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        $el = $null
        foreach ($e in $list) {
            if ($e.Current.Name -like "*搜索*") { $el = $e; break }
        }
        if ($null -eq $el) {
            # 没有叫「搜索」的就取最靠上的那个可编辑框（搜索框永远在顶部）
            $best = $null
            foreach ($e in $list) {
                $r = $e.Current.BoundingRectangle
                if ($r.Width -le 0) { continue }
                if ($null -eq $best -or $r.Y -lt $best.Current.BoundingRectangle.Y) { $best = $e }
            }
            $el = $best
        }
        if ($null -eq $el) { Write-Output "NO_SEARCH_BOX"; exit 5 }
        try {
            [UiaWin32]::Click([int]($el.Current.BoundingRectangle.X + 20), [int]($el.Current.BoundingRectangle.Y + 10))
            Start-Sleep -Milliseconds 150
            [UiaWin32]::Combo(0x11, 0x41)
            Start-Sleep -Milliseconds 80
            [UiaWin32]::Tap(0x2E)
            Start-Sleep -Milliseconds 150
            Set-Clipboard -Value $Name
            Start-Sleep -Milliseconds 120
            [UiaWin32]::Combo(0x11, 0x56)
            Start-Sleep -Milliseconds 400
            $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
            $got = $vp.Current.Value
            if ([string]::IsNullOrWhiteSpace($got)) { Write-Output "EMPTY_AFTER_PASTE"; exit 6 }
            Write-Output ("OK|search|" + $got)
        } catch {
            Write-Output ("UNSUPPORTED|" + $_.Exception.Message)
        }
    }
    "focusinput" {
        # 点聊天输入框（名字里带「语音输入」那个 rich edit）
        if ($null -eq $scope) { Write-Output ("WINDOW_NOT_FOUND|dbg=[" + $Window + "]|num=" + ($Window -match '^\d+$') + "|cands=" + $cands.Count); exit 3 }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $list = $scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        $el = $null
        $bestY = -1.0
        foreach ($e in $list) {
            $r = $e.Current.BoundingRectangle
            if ($r.Width -le 0) { continue }
            if ($e.Current.Name -like "*搜索*") { continue }
            if ($r.Y -gt $bestY) { $bestY = $r.Y; $el = $e }
        }
        if ($null -eq $el) { Write-Output "NO_INPUT_BOX"; exit 5 }
        $r = $el.Current.BoundingRectangle
        if ($r.Width -le 0) { Write-Output "NO_BOUNDS"; exit 6 }
        [UiaWin32]::Click([int]($r.X + $r.Width / 2), [int]($r.Y + $r.Height / 2))
        Write-Output ("OK|mouse|input|" + $el.Current.Name)
    }
    "fill" {
        # 在窗口里找一个可见的输入框，点进去再把文字粘上
        if ($null -eq $scope) { Write-Output "WINDOW_NOT_FOUND"; exit 3 }
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Edit)
        $list = @($scope.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond))
        $vis = @()
        foreach ($e in $list) {
            $r = $e.Current.BoundingRectangle
            if ($r.Width -le 2 -or $r.Height -le 2) { continue }
            if ($r.X + $r.Width -le 0 -or $r.Y + $r.Height -le 0) { continue }
            $vis += [pscustomobject]@{ X = $r.X + $r.Width / 2; Y = $r.Y + $r.Height / 2; Name = $e.Current.Name }
        }
        $sorted = @($vis | Sort-Object Y, X)
        if ($sorted.Count -eq 0) {
            # 没有标准 Edit（比如 Win11 记事本是 Pane）→ 点窗口中间偏上的位置再粘
            $wr = $scope.Current.BoundingRectangle
            if ($wr.Width -gt 50 -and $wr.Height -gt 50) {
                [UiaWin32]::Click([int]($wr.X + $wr.Width * 0.5), [int]($wr.Y + $wr.Height * 0.45))
                Start-Sleep -Milliseconds 300
                Set-Clipboard -Value $Name
                Start-Sleep -Milliseconds 150
                [UiaWin32]::Combo(0x11, 0x56)
                Start-Sleep -Milliseconds 350
                Write-Output ("OK|fill|0|居中点击|" + $Name)
                exit 0
            }
            Write-Output "NO_EDIT"; exit 5
        }
        $idx = [Math]::Max(1, [Math]::Min($Index, $sorted.Count)) - 1
        $hit = $sorted[$idx]
        [UiaWin32]::Click([int]$hit.X, [int]$hit.Y)
        Start-Sleep -Milliseconds 250
        Set-Clipboard -Value $Name
        Start-Sleep -Milliseconds 150
        [UiaWin32]::Combo(0x11, 0x56)
        Start-Sleep -Milliseconds 350
        Write-Output ("OK|fill|" + $sorted.Count + "|" + $hit.Name + "|" + $Name)
    }
    default { Write-Output "BAD_ACTION"; exit 2 }
}
