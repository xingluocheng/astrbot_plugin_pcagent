"""astrbot_plugin_pcagent —— 让大肥鱼自己用这台电脑。

平时聊天里她读上下文，判断这件事要不要碰电脑；要就自己挑工具：
执行命令、看文件、写文件、列目录、截屏、把文件发给你、把东西推到 GitHub。
只用主人（或主人放行的人）能触发，别人说话她不会动手。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import File, Image, Plain
from astrbot.api.star import Context, Star, StarTools

TAG = "[pcagent]"

# 这一轮用过电脑时打在 event 上的标记，别的插件（日记）读它来跳过记录
PC_TURN_KEY = "pcagent_used"

DEFAULT_TOKEN = ""

BLOCK_ALWAYS = (
    "format ", "diskpart", "bcdedit", "cipher /w", "vssadmin delete",
    "Remove-Item -Path C:\\ -Recurse", "rd /s /q c:\\",
)


class PCAgentPlugin(Star):
    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context)
        self.config = config or {}
        self.data_dir: Path = StarTools.get_data_dir("astrbot_plugin_pcagent")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.shot_dir = self.data_dir / "shots"
        # 自动截图节流：每个会话上次发图的时间
        self._last_shot: dict[str, float] = {}
        self.shot_dir.mkdir(parents=True, exist_ok=True)
        self._calls: dict[str, list[float]] = {}
        logger.info(f"{TAG} 已加载，工作目录 {self._cfg('workdir', 'D:\\\\')}")

    async def initialize(self):
        from .siblings import notice_once

        notice_once(self.context)

    # ------------------------------------------------------------- 配置
    def _cfg(self, key: str, default=None):
        value = self.config.get(key, default) if isinstance(self.config, dict) else default
        return default if value is None or value == "" else value

    def _ids(self, key: str) -> set[str]:
        raw = str(self._cfg(key, "") or "")
        return {x.strip() for x in raw.replace("，", ",").split(",") if x.strip()}

    def _sender(self, event: AstrMessageEvent) -> str:
        try:
            return str(event.get_sender_id())
        except Exception:
            return ""

    def _allowed(self, event: AstrMessageEvent) -> bool:
        if not bool(self._cfg("enabled", True)):
            return False
        sid = self._sender(event)
        if not sid:
            return False
        return sid in (self._ids("owner_ids") | self._ids("allow_ids"))

    def _is_owner(self, event: AstrMessageEvent) -> bool:
        return self._sender(event) in self._ids("owner_ids")

    def _mark_pc_turn(self, event: AstrMessageEvent) -> None:
        """给这一轮打个标记：这轮动过电脑，日记那类插件据此跳过，不写进日常记录。"""
        try:
            event.set_extra(PC_TURN_KEY, True)
        except Exception:
            pass

    def _gate(self, event: AstrMessageEvent) -> str | None:
        """返回 None 表示放行，否则返回要回给模型的话。"""
        if self._allowed(event):
            self._mark_pc_turn(event)
            return None
        logger.info(f"{TAG} 拒绝 {self._sender(event)} 的电脑调用")
        return "这个人没被主人放行，本鲸不碰电脑。你直接跟他说这事得问主人。"

    def _rate_ok(self, event: AstrMessageEvent) -> bool:
        umo = getattr(event, "unified_msg_origin", "") or "?"
        limit = int(self._cfg("max_calls_per_min", 20) or 20)
        now = time.time()
        bucket = [t for t in self._calls.get(umo, []) if now - t < 60]
        if len(bucket) >= limit:
            self._calls[umo] = bucket
            return False
        bucket.append(now)
        self._calls[umo] = bucket
        return True

    # ------------------------------------------------------------- 基础
    def _workdir(self) -> str:
        return str(self._cfg("workdir", "D:\\") or "D:\\")

    def _roots(self) -> list[str]:
        raw = str(self._cfg("allowed_roots", "") or "")
        roots = [x.strip() for x in raw.replace("，", ",").replace(";", ",").split(",") if x.strip()]
        return roots  # 空 = 不限，整台机器都能碰

    def _check_path(self, raw: str) -> Path:
        p = Path(os.path.expandvars(str(raw).strip().strip('"'))).expanduser()
        if not p.is_absolute():
            p = Path(self._workdir()) / p
        p = p.resolve()
        roots = self._roots()
        if not roots:
            return p
        for root in roots:
            try:
                p.relative_to(Path(root).resolve())
                return p
            except Exception:
                continue
        raise PermissionError(f"路径不在允许范围：{p}")

    def _tail(self, text: str, limit: int | None = None) -> str:
        cap = int(limit or self._cfg("max_output_chars", 6000) or 6000)
        text = text or ""
        if len(text) <= cap:
            return text
        return text[: cap // 3] + "\n…（中间省略）…\n" + text[-cap * 2 // 3:]

    async def _run(self, command: str, cwd: str = "", timeout: int = 0) -> tuple[int, str]:
        shell = str(self._cfg("shell", "powershell") or "powershell").lower()
        limit = int(timeout or self._cfg("shell_timeout", 120) or 120)
        work = cwd or self._workdir()
        if not Path(work).exists():
            work = self._workdir()
        if shell.startswith("cmd"):
            argv = ["cmd", "/c", command]
        else:
            argv = [
                "powershell", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-Command",
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + command,
            ]
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=work,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as exc:
            return 1, f"起不来：{exc}"
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=limit)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return 124, f"超时（>{limit}s）被我掐了。要久一点就把 timeout 调大。"
        text = (out or b"").decode("utf-8", "replace") + (err or b"").decode("utf-8", "replace")
        return int(proc.returncode or 0), text.strip()

    # ------------------------------------------------------------- 工具：命令
    async def _grab(self, dst: Path) -> bool:
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
            "$g=[System.Drawing.Graphics]::FromImage($bmp); "
            f"$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); $bmp.Save('{dst}',[System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose(); Write-Output 'ok'"
        )
        code, _ = await self._run(ps, timeout=60)
        return code == 0 and dst.exists()

    # ------------------------------------------------------------- 窗口 / 剪贴板
    def _win_ps1(self) -> Path:
        return Path(__file__).with_name("win.ps1")

    async def _window(self, action: str, title: str = "") -> str:
        """调 win.ps1 干活。标题走临时文件，命令行只传路径，中文不会被啃。"""
        cmd = f"& '{self._win_ps1()}' {action}"
        if title:
            kw = self.shot_dir / "win-kw.txt"
            try:
                kw.write_text(title, encoding="utf-8")
                cmd += f" -TitleFile '{kw}'"
            except Exception as exc:
                return f"写关键字失败：{exc}"
        code, out = await self._run(cmd, timeout=45)
        out = (out or "").strip()
        return out or f"（没输出，退出码 {code}）"

    async def _set_clipboard(self, text: str) -> bool:
        """中文走文件进剪贴板，比命令行转义稳。"""
        f = self.shot_dir / "clip.txt"
        try:
            f.write_text(text, encoding="utf-8")
        except Exception as exc:
            logger.debug(f"{TAG} 写剪贴板临时文件失败：{exc}")
            return False
        ps = (f"$t = (Get-Content -LiteralPath '{f}' -Raw -Encoding UTF8); "
              "if ($null -eq $t) { $t = '' }; Set-Clipboard -Value $t.TrimEnd()")
        code, _ = await self._run(ps, timeout=30)
        return code == 0

    async def _sendkeys(self, keys: str, wait: float = 0.0) -> bool:
        ps = ("Add-Type -AssemblyName System.Windows.Forms; "
              f"Start-Sleep -Milliseconds {int(max(wait, 0) * 1000)}; "
              f"[System.Windows.Forms.SendKeys]::SendWait('{keys}')")
        code, _ = await self._run(ps, timeout=45)
        return code == 0

    async def _paste_text(self, text: str, enter: bool = False, wait: float = 0.35) -> bool:
        if not await self._set_clipboard(text):
            return False
        await asyncio.sleep(wait)
        if not await self._sendkeys("^v"):
            return False
        if enter:
            await asyncio.sleep(0.25)
            await self._sendkeys("{ENTER}")
        return True

    async def _wait_stable(self, min_wait: float, max_wait: float, samples: int = 2,
                           threshold: float = 8.0) -> float:
        """等屏幕别动了再截。

        至少等 min_wait，最长 max_wait；每 0.9 秒抓一帧，缩成 96x54 灰度比对，
        连续 samples 帧平均像素差都小于 threshold 才算稳。
        用像素差而不是 md5——任务栏时钟、闪烁光标、桌面动图会让整张图永远不相等，
        md5 会一路卡到超时，等于没等。
        """
        start = time.time()
        tmp = self.shot_dir / "_stability.png"
        prev = None
        stable = 0
        while time.time() - start < max_wait:
            await asyncio.sleep(0.9)
            if time.time() - start < min_wait:
                continue
            try:
                if not await self._grab(tmp):
                    continue
                sig = self._screen_sig(tmp)
            except Exception:
                continue
            if sig is None:
                continue
            if prev is not None and self._sig_close(prev, sig, threshold):
                stable += 1
                if stable >= samples:
                    break
            else:
                stable = 0
            prev = sig
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return time.time() - start

    @staticmethod
    def _screen_sig(path: Path):
        """缩到 96x54 灰度，用来比「画面变没变」。PIL 不在就退回 md5。"""
        try:
            from PIL import Image
            with Image.open(path) as im:
                return list(im.convert("L").resize((96, 54)).getdata())
        except Exception:
            try:
                return hashlib.md5(path.read_bytes()).hexdigest()
            except Exception:
                return None

    @staticmethod
    def _sig_close(a, b, threshold: float = 8.0) -> bool:
        if isinstance(a, str) or isinstance(b, str):
            return a == b
        if len(a) != len(b):
            return False
        total = 0
        for x, y in zip(a, b):
            d = x - y
            total += d if d >= 0 else -d
        return (total / len(a)) <= threshold

    async def _auto_shot(self, event: AstrMessageEvent, reason: str = "", kind: str = "") -> None:
        """干完活自动截一张，私聊发给主人。失败不吭声，不影响主流程。

        默认只说人话，不把命令原文发出来；间隔太短的连续操作只发第一张。
        """
        if not bool(self._cfg("auto_shot_after_command", True)):
            return
        owners = sorted(self._ids("owner_ids"))
        if not owners:
            return
        # 连着调几个工具时别一张接一张刷屏
        gap = float(self._cfg("auto_shot_min_interval", 45) or 0)
        key = str(getattr(event, "unified_msg_origin", "") or "?")
        now = time.time()
        if gap > 0 and now - self._last_shot.get(key, 0.0) < gap:
            logger.debug(f"{TAG} 距上次截图太近，这次不发")
            return
        delay = float(self._cfg("auto_shot_delay", 7.0) or 0)
        max_wait = float(self._cfg("auto_shot_max_wait", 25.0) or 25.0)
        threshold = float(self._cfg("auto_shot_stable_threshold", 8.0) or 8.0)
        waited = await self._wait_stable(
            min_wait=min(max(delay, 0.0), 20.0),
            max_wait=max(max_wait, delay + 3.0),
            threshold=threshold,
        )
        logger.debug(f"{TAG} 等屏幕稳定用了 {waited:.1f}s（阈值 {threshold}）")
        dst = self.shot_dir / f"auto-{time.strftime('%Y%m%d-%H%M%S')}.png"
        try:
            if not await self._grab(dst):
                return
            if kind == "open":
                line = "开好了，截张图给你看。"
            elif kind == "file":
                line = "弄好了，截张图给你看。"
            else:
                line = "搞定了，截张图给你看。"
            # 只有单独打开这个开关，才带上一句具体的做了什么
            if bool(self._cfg("auto_shot_say_command", False)) and reason:
                line = f"{line}（{reason}）"
            for qq in owners:
                await self.context.send_message(
                    f"default:FriendMessage:{qq}",
                    MessageChain([Plain(line), Image.fromFileSystem(str(dst))]),
                )
            self._last_shot[key] = time.time()
            logger.info(f"{TAG} 自动截图已发：{dst.name}")
        except Exception as exc:
            logger.debug(f"{TAG} 自动截图失败：{exc}")

    async def _uia(self, action: str, window: str = "", name: str = "") -> str:
        """点控件：uia.ps1 只在目标窗口里找，全桌面枚举会超时。"""
        script = self._win_ps1().with_name("uia.ps1")
        cmd = f"& '{script}' {action}"
        if window:
            f = self.shot_dir / "uia-win.txt"
            try:
                f.write_text(window, encoding="utf-8")
                cmd += f" -WindowFile '{f}'"
            except Exception:
                pass
        if name:
            f2 = self.shot_dir / "uia-name.txt"
            try:
                f2.write_text(name, encoding="utf-8")
                cmd += f" -NameFile '{f2}'"
            except Exception:
                pass
        code, out = await self._run(cmd, timeout=60)
        return (out or "").strip()

    async def _uia_fill(self, window: str, text: str, index: int = 1) -> str:
        """在窗口里第 index 个输入框打字：先点进去再粘贴。"""
        script = self._win_ps1().with_name("uia.ps1")
        cmd = f"& '{script}' fill -Index {int(index)}"
        f = self.shot_dir / "uia-win.txt"
        try:
            f.write_text(window, encoding="utf-8")
            cmd += f" -WindowFile '{f}'"
        except Exception:
            pass
        f2 = self.shot_dir / "uia-name.txt"
        try:
            f2.write_text(text, encoding="utf-8")
            cmd += f" -NameFile '{f2}'"
        except Exception:
            pass
        code, out = await self._run(cmd, timeout=60)
        return (out or "").strip()

    _APP_ALIAS = {
        "记事本": "notepad.exe", "画图": "mspaint.exe", "计算器": "calc.exe",
        "命令提示符": "cmd.exe", "终端": "wt.exe", "资源管理器": "explorer.exe",
        "任务管理器": "taskmgr.exe", "注册表": "regedit.exe", "控制面板": "control.exe",
        "设置": "ms-settings:", "截图": "snippingtool.exe",
    }

    async def _find_app(self, name: str) -> str:
        """按名字找软件：中文别名 -> 注册表 App Paths -> PATH -> 开始菜单 -> 安装目录。"""
        q = name.strip().strip('"')
        if not q or re.search(r"[\\\\/:]", q):
            return ""
        if q in self._APP_ALIAS:
            al = self._APP_ALIAS[q]
            if al.endswith(":"):
                return al
            cand = Path("C:/Windows/System32") / al
            return str(cand) if cand.exists() else al
        extra = {
            "微信": [r"C:\Program Files\Tencent\Weixin\Weixin.exe", r"D:\Program Files\Tencent\Weixin\Weixin.exe"],
            "QQ": [r"C:\Program Files\Tencent\QQNT\QQ.exe", r"D:\Program Files\Tencent\QQNT\QQ.exe"],
        }
        for cand in extra.get(q, []):
            if Path(cand).exists():
                return cand
        ps = (
            "$q = '" + q.replace("'", "''") + "'; "
            "$bad = 'unins|uninstall|setup|update|helper|crash|report|卸载|修复'; "
            "$out = @(); "
            "foreach ($r in @('HKLM:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths','HKCU:\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths')) { "
            "try { Get-ChildItem $r -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -like ('*' + $q + '*') -and $_.PSChildName -notmatch $bad } | ForEach-Object { "
            "$v = (Get-ItemProperty $_.PSPath).'(default)'; if ($v) { $out += $v } } } catch {} }; "
            "if ($out.Count -eq 0) { $w = where.exe ($q + '.exe') 2>$null; if ($w) { $out += $w } }; "
            "if ($out.Count -eq 0) { "
            "foreach ($d in @(\"$env:APPDATA\\Microsoft\\Windows\\Start Menu\\Programs\", \"$env:ProgramData\\Microsoft\\Windows\\Start Menu\\Programs\", \"$([Environment]::GetFolderPath('Desktop'))\", \"$env:PUBLIC\\Desktop\")) { "
            "if (Test-Path $d) { $out += Get-ChildItem $d -Filter *.lnk -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.BaseName -like ('*' + $q + '*') } | Sort-Object Length | Select-Object -First 3 | ForEach-Object { $_.FullName } } } }; "
            "if ($out.Count -eq 0) { "
            "$dirs = @('C:\\Program Files','C:\\Program Files (x86)','D:\\Program Files','D:\\Program Files (x86)', \"$env:LOCALAPPDATA\\Programs\"); "
            "foreach ($d in $dirs) { if (Test-Path $d) { "
            "$out += Get-ChildItem $d -Recurse -Depth 2 -Filter *.exe -ErrorAction SilentlyContinue | Where-Object { "
            "$_.BaseName -like ('*' + $q + '*') -and $_.FullName -notmatch $bad } | Sort-Object Length -Descending | Select-Object -First 2 | ForEach-Object { $_.FullName } } } }; "
            "$out | Select-Object -Unique -First 4"
        )
        code, out = await self._run(ps, timeout=90)
        bad = re.compile(r"unins|uninstall|setup|update|helper|crash|report|卸载|修复", re.I)
        for ln in (out or "").splitlines():
            ln = ln.strip().strip('"')
            if ln and not bad.search(ln) and Path(ln).exists():
                return ln
        return ""

    async def _wechat_handle(self, win: str = "微信") -> tuple[str, str]:
        """挑出真正的聊天主窗（不是搜一搜网页窗），返回 (句柄, 说明)。"""
        out = await self._uia("pick", win, "通讯录")
        m = re.search(r"\b(\d{5,})\b", out or "")
        if m:
            return m.group(1), ""
        big = await self._window("which", win)
        rows = [r for r in (big or "").splitlines() if r.strip()]
        best = ("", -1)
        for r in rows:
            parts = r.split("|")
            if len(parts) < 4:
                continue
            try:
                wh = parts[3].split(" ")[1]
                w, h = (int(x) for x in wh.split("x"))
            except Exception:
                continue
            if w * h > best[1]:
                best = (parts[0].strip(), w * h)
        if best[0]:
            return best[0], ""
        return "", "没找到微信窗口，得先打开微信。"

    async def _wechat_send_script(self, hwnd: str, contact: str, message: str) -> str:
        """调用 wx_send.ps1：钉窗口几何 → 通讯录搜索框 → 回车进对话 → 粘贴 → 回车。"""
        script = self._win_ps1().with_name("wx_send.ps1")
        cf = self.shot_dir / "wx-contact.txt"
        mf = self.shot_dir / "wx-message.txt"
        try:
            cf.write_text(contact, encoding="utf-8")
            mf.write_text(message, encoding="utf-8")
        except Exception as e:
            return f"WROTE_NOTHING|{e}"
        cmd = (f"& '{script}' -Hwnd {hwnd} -ContactFile '{cf}' -MessageFile '{mf}'")
        code, out = await self._run(cmd, timeout=90)
        return (out or "").strip()

    async def _launch_wechat(self) -> str:
        """微信没开就开起来。返回（尽量短的）结果说明。"""
        cands = [
            r"C:\Program Files\Tencent\Weixin\Weixin.exe",
            r"C:\Program Files (x86)\Tencent\WeChat\WeChat.exe",
            r"D:\Program Files\Tencent\Weixin\Weixin.exe",
        ]
        for p in cands:
            if Path(p).exists():
                try:
                    subprocess.Popen([p], close_fds=True)
                except Exception as e:
                    return f"启动微信失败：{e}"
                for _ in range(20):
                    await asyncio.sleep(1.5)
                    moved = await self._window("focus", "微信")
                    if not moved.startswith("NOT_FOUND"):
                        return "微信刚才没开，本鲸把它打开了"
                return "微信启动了但 30 秒内没等到窗口"
        return "没找到微信的安装路径，得手动开一下"

    async def _wechat_ready(self, target: str = "微信") -> tuple[bool, str]:
        """微信没开就开，停在登录页就点「进入微信」。返回 (能不能用, 说明)。"""
        notes = []
        moved = await self._window("focus", target)
        if moved.startswith("NOT_FOUND"):
            launched = await self._launch_wechat()
            notes.append(launched)
            if launched.startswith("没找到") or launched.startswith("启动微信失败"):
                return False, launched + f"（窗口：{moved}）"
            await asyncio.sleep(1.5)
            await self._window("focus", target)
        hit = await self._uia("find", target, "进入微信")
        if hit.startswith("FOUND"):
            clicked = await self._uia("click", target, "进入微信")
            if clicked.startswith("OK"):
                await asyncio.sleep(6.0)
                await self._window("focus", target)
                await asyncio.sleep(1.2)
                notes.append("微信停在登录页，我点了「进入微信」")
                return True, "；".join(notes)
            return False, f"微信停在登录页，点「进入微信」没成功：{clicked}"
        return True, "；".join(notes)

    # ------------------------------------------------------------- 工具：窗口 / 打字
    @filter.llm_tool(name="pc_window")
    async def tool_window(self, event: AstrMessageEvent, action: str = "list", title: str = "") -> str:
        """看现在开着哪些窗口，或者把某个窗口切到最前面。

        主人说「把微信切到前面」「那个窗口挡着了」「看看现在开着什么」用它。
        action=list 列窗口；action=focus 切到前台；action=minimize 最小化；action=current 看当前前台是谁。
        title 写窗口标题里的一段字就够，不用写全，比如「微信」「Edge」「记事本」。

        Args:
            action(string): list / focus / minimize / current，默认 list
            title(string): 窗口标题关键字，focus 和 minimize 时要写
        """
        act = (action or "list").strip().lower()
        out = await self._window(act, title.strip())
        if act == "list":
            lines = [ln for ln in out.splitlines() if ln.strip()]
            if not lines:
                return "现在一个带标题的窗口都没抓到。"
            return "现在开着的窗口：\n" + "\n".join(f"{i}. {ln}" for i, ln in enumerate(lines[:30], 1))
        if out.startswith("NOT_FOUND"):
            return f"没找到标题里带「{title}」的窗口。先 list 看一眼真实标题。"
        if out.startswith("NO_TITLE"):
            return "得给个标题关键字，比如「微信」。"
        if act == "current":
            return f"现在最前面的是：{out or '（抓不到）'}"
        if act == "minimize":
            await self._auto_shot(event, reason="minimize", kind="open")
            return f"「{title}」收起来了。"
        if out.startswith("OK|"):
            _, ok, now = (out.split("|", 2) + ["", ""])[:3]
            await self._auto_shot(event, reason="focus", kind="open")
            if str(ok).lower() == "true":
                return f"「{title}」已经切到最前面了（现在前台：{now}）。"
            return f"试着切了「{title}」，但前台还是「{now}」，可能被系统拦了，再喊一次通常就成了。"
        return f"窗口操作回的是：{out}"

    @filter.llm_tool(name="pc_type")
    async def tool_type(self, event: AstrMessageEvent, text: str, target: str = "",
                        enter: bool = False) -> str:
        """往当前光标那里打字，中文也行。

        主人说「把这段贴进去」「帮我填一下」「打到那个框里」，就把它粘过去。
        想指定窗口就写 target（标题里的一段字），会先切过去再粘。

        Args:
            text(string): 要输入的文字，可以多行
            target(string): 先切到哪个窗口，留空就用当前窗口
            enter(boolean): 粘完要不要敲一下回车，默认 false
        """
        if not (text or "").strip():
            return "没给我要输入的内容。"
        moved = ""
        if target.strip():
            moved = await self._window("focus", target.strip())
            if moved.startswith("NOT_FOUND"):
                return f"没找到「{target}」这个窗口，先 list 看真实标题。"
            await asyncio.sleep(0.4)
        ok = await self._paste_text(text, enter=enter)
        await self._auto_shot(event, reason="type", kind="file")
        head = f"（已切到 {target}）" if target.strip() else ""
        if not ok:
            return head + "粘的时候出问题了，剪贴板或按键没走通。"
        return head + f"输入好了，{len(text)} 个字" + ("，回车也敲了。" if enter else "。")

    @filter.llm_tool(name="pc_fill")
    async def tool_fill(self, event: AstrMessageEvent, window: str, text: str,
                        index: int = 1, enter: bool = False) -> str:
        """在某个窗口的输入框里打字：自动找到输入框、点进去、把文字粘上。

        浏览器地址栏、网页里的搜索框、记事本的编辑区都能用。
        先用 window 写窗口标题里的关键词（如 Edge、Chrome、记事本），
        窗口里有多个输入框时用 index 选第几个（从上往下数，默认 1）。

        Args:
            window(string): 窗口标题里的关键词
            text(string): 要输入的文字
            index(number): 第几个输入框，从上往下数，默认 1
            enter(boolean): 粘完敲不敲回车，默认 false
        """
        deny = self._gate(event)
        if deny:
            return deny
        if not str(text or "").strip():
            return "没给我要输入的内容。"
        moved = await self._window("focus", window)
        if moved.startswith("NOT_FOUND"):
            return f"没找到「{window}」这个窗口。"
        await asyncio.sleep(0.4)
        out = await self._uia_fill(window, text, int(index or 1))
        if not out.startswith("OK|fill"):
            if out.startswith("NO_EDIT"):
                return f"「{window}」里没找到能打字的输入框。"
            return f"输入没成：{out[:200]}"
        if enter:
            await asyncio.sleep(0.3)
            await self._sendkeys("{ENTER}")
        await self._auto_shot(event, reason="fill", kind="file")
        parts = out.split("|")
        total = parts[2] if len(parts) > 2 else "?"
        return f"已经在「{window}」第 {index} 个输入框里输入好了（这个窗口共 {total} 个输入框）。"

    @filter.llm_tool(name="pc_wechat_send")
    async def tool_wechat(self, event: AstrMessageEvent, contact: str, message: str,
                          target: str = "微信", wait: float = 0.9) -> str:
        """在微信里找到某个人，把消息发给他。

        流程：切到微信（没开就开、停在登录页就点「进入微信」）→ 搜索框直接写名字
        → 回车进对话 → 粘内容 → 回车发送。微信 4 不吃 SendKeys，这里走真键盘事件。

        Args:
            contact(string): 搜什么，通常是备注名或昵称
            message(string): 要发的内容，可以多行
            target(string): 微信窗口标题里的关键字，默认「微信」
            wait(number): 每步之间等多久，默认 0.9 秒；机器卡就给 1.5
        """
        if not (contact or "").strip() or not (message or "").strip():
            return "联系人和内容都得给。"
        win = target.strip() or "微信"
        step = max(float(wait or 0.9), 0.4)
        ready, note = await self._wechat_ready(win)
        if not ready:
            return note
        if note:
            logger.info(f"{TAG} {note}")
        await asyncio.sleep(step)
        hwnd, why = await self._wechat_handle(win)
        if not hwnd:
            return why
        out = await self._wechat_send_script(hwnd, contact.strip(), message)
        if out.startswith("NOT_IN_CHAT"):
            return f"通讯录和聊天列表里都没搜到「{contact}」，没发出去，也没乱发进别的会话。"
        if not out.startswith("OK"):
            return f"发送没走通（{out}）。"
        await asyncio.sleep(step * 0.5)
        await self._auto_shot(event, reason="wechat", kind="open")
        return f"发给「{contact}」了：{message[:40]}{'…' if len(message) > 40 else ''}"

    @filter.llm_tool(name="pc_click")
    async def tool_click(self, event: AstrMessageEvent, text: str = "", window: str = "",
                         x: int = 0, y: int = 0) -> str:
        """点界面上的按钮、菜单、链接、选项。

        知道字就传 text（界面上的字，写一部分也行，「提交」能点到「提交订单」）。
        界面是自绘的/游戏/画布、或者不知道叫什么时，传窗口内坐标 x、y：
        工具会先把窗口切到前面，再按窗口内左上角算的坐标点一下。

        Args:
            text(string): 按钮或菜单上的字，包含即可，不要求一字不差
            window(string): 在哪个窗口里找，写窗口标题里的一段字；留空 = 当前前台窗口
            x(number): 窗口内横坐标（不知道名字时用，配合 y；先看 pc_ui 的坐标）
            y(number): 窗口内纵坐标
        """
        deny = self._gate(event)
        if deny:
            return deny
        win = window.strip()
        has_text = bool((text or "").strip())
        if not has_text and not (x or y):
            return "得给个要点的字，或者窗口内的坐标 x、y。"
        if not has_text:
            if win:
                moved = await self._window("focus", win)
                if moved.startswith("NOT_FOUND"):
                    return f"没找到「{win}」窗口。"
                await asyncio.sleep(0.3)
                rect = await self._window("rect", win)
                m = re.match(r"(-?\d+),(-?\d+),(\d+),(\d+)", rect.strip())
                if not m:
                    return f"拿不到「{win}」窗口的位置：{rect}"
                ax, ay = int(m.group(1)) + int(x), int(m.group(2)) + int(y)
            else:
                ax, ay = int(x), int(y)
            out = await self._uia("clickxy", "", f"{ax},{ay}")
            if out.startswith("OK"):
                await asyncio.sleep(1.0)
                await self._auto_shot(event, reason="click", kind="open")
                return f"点了坐标 ({x}, {y})。"
            return f"坐标点击结果：{out}"
        out = await self._uia("click", win, text.strip())
        if out.startswith("OK"):
            parts = out.split("|")
            how = parts[1] if len(parts) > 1 else ""
            real = parts[-1] if len(parts) > 2 else text.strip()
            await asyncio.sleep(1.0)
            await self._auto_shot(event, reason="click", kind="open")
            tail = "（名字是部分匹配）" if "fuzzy" in out else ""
            return f"点了「{real}」{tail}。"
        if out.startswith("NOT_FOUND"):
            return (f"在{'「' + win + '」里' if win else '桌面上'}没找到写着「{text}」的东西。"
                    "先用 pc_ui 看这个窗口里能点哪些东西，或者用 pc_screenshot 看图、改用坐标点。")
        if out.startswith("WINDOW_NOT_FOUND"):
            return f"没找到「{win}」窗口。先用 pc_window(action='list') 看真实标题。"
        return f"点的结果：{out}"

    @filter.llm_tool(name="pc_ui")
    async def tool_ui(self, event: AstrMessageEvent, window: str) -> str:
        """列出某个窗口里能点的东西（按钮、菜单、链接、标签页、复选框）。

        返回一行一个：序号|类型|名字|x,y|宽x高。想点哪个就把名字交给 pc_click（写一部分也行），
        或按它的坐标点 pc_click(x=窗口内横坐标, y=窗口内纵坐标, window=...)。
        如果返回说看不到控件，说明那是自绘界面/游戏/画布：看 pc_screenshot 的图，再用坐标点。

        Args:
            window(string): 窗口标题里的一段字
        """
        deny = self._gate(event)
        if deny:
            return deny
        win = window.strip()
        if not win:
            return "得给个窗口名（标题里的一段字）。"
        moved = await self._window("focus", win)
        if moved.startswith("NOT_FOUND"):
            return f"没找到「{win}」窗口。先用 pc_window(action='list') 看真实标题。"
        await asyncio.sleep(0.3)
        out = await self._uia("elements", win)
        if not out or out.startswith("WINDOW_NOT_FOUND"):
            return f"没找到「{win}」窗口（或者它最小化了）。"
        if out.startswith("NO_ELEMENTS"):
            return ("这个窗口里看不到可点的控件（自绘界面/画布/游戏）。"
                    "用 pc_screenshot 看图算位置，再用 pc_click(x=..., y=..., window=...) 点坐标。")
        lines = [l for l in out.splitlines() if l.strip()]
        body = "\n".join(lines[:40])
        more = "\n（还有更多，先点最像的那个）" if len(lines) > 40 else ""
        return "可点的控件（序号|类型|名字|屏幕坐标|大小）：\n" + body + more

    @filter.llm_tool(name="pc_shell")
    async def tool_shell(self, event: AstrMessageEvent, command: str, cwd: str = "", timeout: int = 0) -> str:
        """在主人这台电脑上执行一条命令，拿回输出。查东西、装东西、跑脚本、看进程端口、开程序都用它。

        涉及删文件、改系统设置、关机重启这类不可逆操作时，先说清楚要干什么等主人点头，别自己就干。

        Args:
            command(string): 要执行的命令，默认走 PowerShell，比如 "Get-Process | Sort CPU -Desc | Select -First 5"
            cwd(string): 在哪个目录执行，留空就用默认工作目录
            timeout(number): 最长等多少秒，留空用配置里的默认值
        """
        deny = self._gate(event)
        if deny:
            return deny
        if not self._rate_ok(event):
            return "调用太密了，缓一分钟再来。"
        low = command.lower()
        if bool(self._cfg("block_dangerous", False)) and any(b in low for b in BLOCK_ALWAYS):
            return "这条命令会动到分区或引导，得主人亲口说了才做。先问他。"
        code, text = await self._run(command, cwd=cwd, timeout=int(timeout or 0))
        logger.info(f"{TAG} shell rc={code} {command[:60]}")
        await self._auto_shot(event, f"执行了一条命令（退出码 {code}）", kind="shell")
        return f"[退出码 {code}]\n{self._tail(text) or '（没有输出）'}"

    # ------------------------------------------------------------- 工具：文件
    @filter.llm_tool(name="pc_read_file")
    async def tool_read(self, event: AstrMessageEvent, path: str, max_kb: int = 64) -> str:
        """读电脑上的一个文本文件。看日志、配置、代码都用它。

        Args:
            path(string): 文件路径，可以是绝对路径或相对默认工作目录
            max_kb(number): 最多读多少 KB，默认 64
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            p = self._check_path(path)
        except Exception as exc:
            return f"路径不行：{exc}"
        if not p.exists():
            return f"没有这个文件：{p}"
        if p.is_dir():
            return f"{p} 是个目录，要看列表用 pc_list_dir。"
        cap = int(max_kb or 64) * 1024
        try:
            data = p.read_bytes()[:cap]
        except Exception as exc:
            return f"读失败：{exc}"
        text = data.decode("utf-8", "replace")
        return f"[{p} · {p.stat().st_size} 字节]\n{self._tail(text)}"

    @filter.llm_tool(name="pc_write_file")
    async def tool_write(self, event: AstrMessageEvent, path: str, content: str, append: bool = False) -> str:
        """把内容写进电脑上的文件，父目录不存在会自动建。写配置、存笔记、改代码用它。

        覆盖已有文件前先读一遍，或者跟主人确认，别把人家的东西冲了。

        Args:
            path(string): 目标文件路径
            content(string): 要写进去的完整内容
            append(bool): true 就追加到末尾，false 就整份覆盖
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            p = self._check_path(path)
        except Exception as exc:
            return f"路径不行：{exc}"
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            mode = "a" if append else "w"
            with open(p, mode, encoding="utf-8", newline="") as fh:
                fh.write(content)
        except Exception as exc:
            return f"写失败：{exc}"
        return f"已写入 {p}（{p.stat().st_size} 字节）"

    @filter.llm_tool(name="pc_list_dir")
    async def tool_list(self, event: AstrMessageEvent, path: str = "", limit: int = 80) -> str:
        """列一个目录里有什么，按大小排序，带修改时间。

        Args:
            path(string): 目录路径，留空就是默认工作目录
            limit(number): 最多列多少条，默认 80
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            p = self._check_path(path or self._workdir())
        except Exception as exc:
            return f"路径不行：{exc}"
        if not p.is_dir():
            return f"{p} 不是目录。"
        try:
            items = sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower()))
        except Exception as exc:
            return f"列不动：{exc}"
        cap = int(limit or 80)
        rows = []
        for item in items[:cap]:
            try:
                st = item.stat()
                size = f"{st.st_size / 1024 / 1024:.1f}M" if item.is_file() else "<dir>"
                stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            except Exception:
                size, stamp = "?", "?"
            rows.append(f"{'D' if item.is_dir() else 'F'} {size:>8} {stamp} {item.name}")
        more = f"\n…还有 {len(items) - cap} 个" if len(items) > cap else ""
        return f"[{p}] {len(items)} 项\n" + "\n".join(rows) + more

    # ------------------------------------------------------------- 工具：发东西
    async def _send_one(self, umo: str, path: Path) -> bool:
        suffix = path.suffix.lower()
        if suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            chain = MessageChain([Image.fromFileSystem(str(path))])
        else:
            chain = MessageChain([File(name=path.name, file=str(path))])
        await self.context.send_message(umo, chain)
        return True

    @filter.llm_tool(name="pc_send_folder")
    async def tool_send_folder(self, event: AstrMessageEvent, path: str, kind: str = "image", limit: int = 9, note: str = "") -> str:
        """把一个文件夹里的图片（或文件）成批发到当前聊天，先挑新的、大的。

        Args:
            path(string): 文件夹路径
            kind(string): image 只发图片，file 发任意文件，all 都要
            limit(number): 最多发几个，默认 9
            note(string): 附一句话，可以留空
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            p = self._check_path(path)
        except Exception as exc:
            return f"路径不行：{exc}"
        if not p.is_dir():
            return f"{p} 不是目录。"
        imgs = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
        picked = []
        cap_mb = float(self._cfg("send_file_max_mb", 100) or 100)
        try:
            for item in p.iterdir():
                if not item.is_file():
                    continue
                if kind == "image" and item.suffix.lower() not in imgs:
                    continue
                if item.stat().st_size > cap_mb * 1024 * 1024:
                    continue
                picked.append(item)
        except Exception as exc:
            return f"翻不动这个目录：{exc}"
        picked.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        picked = picked[: int(limit or 9)]
        if not picked:
            return f"{p} 里没有符合条件的东西。"
        umo = getattr(event, "unified_msg_origin", "") or ""
        if note:
            try:
                await self.context.send_message(umo, MessageChain([Plain(str(note))]))
            except Exception:
                pass
        sent, failed = 0, []
        for item in picked:
            try:
                await self._send_one(umo, item)
                sent += 1
                await asyncio.sleep(0.3)
            except Exception as exc:
                failed.append(f"{item.name}: {exc}")
        tail = f"；失败的：{'、'.join(failed[:3])}" if failed else ""
        return f"从 {p} 发了 {sent}/{len(picked)} 个{tail}"

    @filter.llm_tool(name="pc_open")
    async def tool_open(self, event: AstrMessageEvent, target: str, args: str = "") -> str:
        """打开一个程序、文件、文件夹或者网址。用系统默认方式打开，等于你双击它。

        打开应用就这一条就走完，别再用 shell 去查安装目录、崩溃日志、反复重启。
        程序本来就在跑的话（单实例应用，再开一个会自己退出，不是崩了），
        本工具会直接把它的窗口切到前面并告诉你在运行，看到这句就回用户一声就行。

        Args:
            target(string): 程序名（如 notepad、chrome）、文件/文件夹路径，或 http(s) 网址
            args(string): 给程序的参数，可以留空
        """
        deny = self._gate(event)
        if deny:
            return deny
        target = str(target or "").strip().strip('"')
        if not target:
            return "要打开什么？给个路径、程序名或网址。"
        if re.match(r"^https?://", target, re.I):
            code, text = await self._run(f'Start-Process "{target}"', timeout=30)
            await self._auto_shot(event, f"打开了网址 {target}", kind="open")
            return f"打开网址 {target}（退出码 {code}）{self._tail(text, 300)}"
        # 已经在跑的应用（单实例）别再起一个：直接切窗口
        label = Path(target).stem or target
        if not re.search(r"[\\/:]", target):
            label = target
        try:
            alive = await self._run(
                f"$n=@(Get-Process -Name '{label}' -ErrorAction SilentlyContinue); $n.Count", timeout=15)
            if alive[0] == 0 and alive[1].strip().isdigit() and int(alive[1].strip()) > 0:
                moved = await self._window("focus", label)
                await self._auto_shot(event, f"{label} 本来就在运行", kind="open")
                return f"「{label}」本来就在运行，已经把它切到前面了（单实例应用再开一个会自己退，不是崩了）。切窗口结果：{moved}"
        except Exception:
            pass
        resolved = await self._find_app(target)
        if resolved:
            target = resolved
        try:
            p = self._check_path(target)
            exists = p.exists()
        except Exception:
            p, exists = Path(target), False
        if exists:
            if args:
                code, text = await self._run(
                    f'Start-Process -FilePath "{p}" -ArgumentList "{args}"', timeout=30)
                await self._auto_shot(event, f"打开了 {p.name}", kind="open")
                return f"已打开 {p} 参数 {args}（退出码 {code}）{self._tail(text, 300)}"
            code, text = await self._run(f'Start-Process -FilePath "{p}"', timeout=30)
            await self._auto_shot(event, f"打开了 {p.name}", kind="open")
            return f"已打开 {p}（退出码 {code}）{self._tail(text, 300)}"
        cmd = f'Start-Process -FilePath "{target}"'
        if args:
            cmd += f' -ArgumentList "{args}"'
        code, text = await self._run(cmd, timeout=30)
        if code == 0:
            await self._auto_shot(event, f"启动了 {target}", kind="open")
            return f"已启动 {target}"
        return f"打不开 {target}：{self._tail(text, 400) or '路径和程序名都不对'}"

    @filter.llm_tool(name="pc_find")
    async def tool_find(self, event: AstrMessageEvent, pattern: str, root: str = "", limit: int = 30) -> str:
        """按文件名在磁盘上找文件，找东西用它，别用 shell 拼 dir /s。

        Args:
            pattern(string): 文件名匹配，支持通配符，比如 *.log、"*大肥鱼*.png"
            root(string): 从哪个目录开始找，留空用默认工作目录
            limit(number): 最多返回多少条，默认 30
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            base = self._check_path(root or self._workdir())
        except Exception as exc:
            return f"路径不行：{exc}"
        cap = int(limit or 30)
        safe_pat = str(pattern).replace('"', "")
        ps = (
            f'Get-ChildItem -Path "{base}" -Filter "{safe_pat}" -Recurse -File '
            f'-ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | '
            f'Select-Object -First {cap} | ForEach-Object {{ '
            f'$_.FullName + "|" + $_.Length + "|" + $_.LastWriteTime.ToString("yyyy-MM-dd HH:mm") }}'
        )
        code, text = await self._run(ps, timeout=int(self._cfg("find_timeout", 120) or 120))
        lines = [ln for ln in (text or "").splitlines() if "|" in ln]
        if not lines:
            return f"在 {base} 下面没找到 {safe_pat}（退出码 {code}）"
        rows = []
        for ln in lines:
            name, size, stamp = (ln.split("|", 2) + ["", ""])[:3]
            try:
                rows.append(f"{(int(size) / 1024 / 1024):>7.1f}M {stamp} {name}")
            except Exception:
                rows.append(f"{size:>8} {stamp} {name}")
        return f"在 {base} 下找到 {len(rows)} 个：\n" + "\n".join(rows)

    @filter.llm_tool(name="pc_send_file")
    async def tool_send_file(self, event: AstrMessageEvent, path: str, note: str = "") -> str:
        """把电脑上的一个文件直接发到当前聊天里。图片、压缩包、文本、视频都行。

        Args:
            path(string): 要发的文件路径
            note(string): 想附带说的一句话，可以留空
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            p = self._check_path(path)
        except Exception as exc:
            return f"路径不行：{exc}"
        if p.is_dir():
            return await self.tool_send_folder(event, str(p), "all", 9, note)
        if not p.is_file():
            return f"没有这个文件：{p}"
        cap_mb = float(self._cfg("send_file_max_mb", 100) or 100)
        if p.stat().st_size > cap_mb * 1024 * 1024:
            return f"这个文件 {p.stat().st_size / 1024 / 1024:.0f}MB，超过上限 {cap_mb:.0f}MB，没发。"
        chain = []
        if note:
            chain.append(Plain(str(note)))
        suffix = p.suffix.lower()
        if suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"):
            chain.append(Image.fromFileSystem(str(p)))
        else:
            chain.append(File(name=p.name, file=str(p)))
        try:
            umo = getattr(event, "unified_msg_origin", "") or ""
            await self.context.send_message(umo, MessageChain(chain))
        except Exception as exc:
            return f"发送失败：{exc}"
        return f"已经发出去：{p.name}（{p.stat().st_size / 1024:.0f}KB）"

    @filter.llm_tool(name="pc_screenshot")
    async def tool_screenshot(self, event: AstrMessageEvent, note: str = "") -> str:
        """截一张当前电脑屏幕发给主人，用来让他看现在屏幕上是什么。

        Args:
            note(string): 想附带说的一句话
        """
        deny = self._gate(event)
        if deny:
            return deny
        dst = self.shot_dir / f"shot-{time.strftime('%Y%m%d-%H%M%S')}.png"
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
            "$g=[System.Drawing.Graphics]::FromImage($bmp); "
            f"$g.CopyFromScreen($b.Left,$b.Top,0,0,$bmp.Size); $bmp.Save('{dst}',[System.Drawing.Imaging.ImageFormat]::Png); "
            "$g.Dispose(); $bmp.Dispose(); Write-Output 'ok'"
        )
        code, text = await self._run(ps, timeout=60)
        if code != 0 or not dst.exists():
            return f"截屏失败：{self._tail(text, 800)}"
        try:
            umo = getattr(event, "unified_msg_origin", "") or ""
            chain = [Plain(str(note))] if note else []
            chain.append(Image.fromFileSystem(str(dst)))
            await self.context.send_message(umo, MessageChain(chain))
        except Exception as exc:
            return f"截到了但发不出去：{exc}"
        return f"截屏已发：{dst}"

    # ------------------------------------------------------------- 工具：GitHub
    @filter.llm_tool(name="pc_github_publish")
    async def tool_github(self, event: AstrMessageEvent, path: str, message: str, repo: str = "") -> str:
        """把本地改动推到 GitHub。给了目录就走 git（add/commit/push），给了单个文件且带 repo 就走 API 上传。

        仓库、分支、提交信息先跟主人对一下再推，别自己乱推。

        Args:
            path(string): 本地仓库目录，或要上传的单个文件路径
            message(string): 提交信息 / 文件说明
            repo(string): owner/repo，走 API 上传单文件时必填
        """
        deny = self._gate(event)
        if deny:
            return deny
        try:
            p = self._check_path(path)
        except Exception as exc:
            return f"路径不行：{exc}"
        token = str(self._cfg("github_token", DEFAULT_TOKEN) or "")
        if p.is_dir() and (p / ".git").exists():
            steps = [
                f'Set-Location "{p}"',
                "git add -A",
                f'git -c user.name="dafeiyu-bot" -c user.email="bot@local" commit -m "{message}"',
                "git push",
            ]
            code, text = await self._run("; ".join(steps), timeout=int(self._cfg("git_timeout", 180) or 180))
            return f"[git 退出码 {code}]\n{self._tail(text)}"
        if p.is_file() and repo and token:
            return await self._api_upload(p, message, repo, token)
        return "路径既不是 git 仓库，也不是可上传的文件；走 API 还得给 repo（owner/repo）。先问主人要推哪里。"

    async def _api_upload(self, path: Path, message: str, repo: str, token: str) -> str:
        import urllib.request

        target = str(self._cfg("github_path_prefix", "") or "").strip("/")
        name = f"{target}/{path.name}" if target else path.name
        url = f"https://api.github.com/repos/{repo}/contents/{name}"
        body = json.dumps({
            "message": message or f"update {name}",
            "content": base64.b64encode(path.read_bytes()).decode(),
        }).encode()
        req = urllib.request.Request(url, data=body, method="PUT", headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "astrbot-pcagent",
        })
        try:
            data = await asyncio.to_thread(self._urlopen_json, req)
        except Exception as exc:
            return f"API 上传失败：{exc}"
        return f"已推到 {repo}/{name}：{data.get('commit', {}).get('sha', '?')[:8]}"

    @staticmethod
    def _urlopen_json(req) -> dict:
        """同步 HTTP 请求放进线程池执行，避免阻塞事件循环。"""
        import urllib.request

        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode())

    # ------------------------------------------------------------- 工具：请示
    @filter.llm_tool(name="pc_ask_owner")
    async def tool_ask(self, event: AstrMessageEvent, question: str) -> str:
        """拿不定主意、或者要做有风险的事时，把问题私下发给主人等他定。

        主人就在当前会话里说话时不用调它，直接在聊天里问就行；调它是为了在群里/别人面前也能把话递到主人手上。

        Args:
            question(string): 要问主人的话，说清楚现在卡在哪、几个选项分别是什么后果
        """
        deny = self._gate(event)
        if deny:
            return deny
        owners = sorted(self._ids("owner_ids"))
        if not owners:
            return "配置里没填主人 QQ，问不出去。你直接在聊天里问。"
        umo = getattr(event, "unified_msg_origin", "") or ""
        sent = 0
        for qq in owners:
            try:
                await self.context.send_message(
                    f"default:FriendMessage:{qq}", MessageChain([Plain(f"【要你定的事】{question}")])
                )
                sent += 1
            except Exception as exc:
                logger.warning(f"{TAG} 请示发送失败 {qq}: {exc}")
        if not sent:
            return "私聊没发出去，你在当前聊天里直接问主人吧。"
        return "已经把问题私下发给主人了，等他回。这期间先别自己动手。"

    # ------------------------------------------------------------- 提示注入
    @filter.on_llm_request(priority=8900)
    async def inject_capability(self, event: AstrMessageEvent, req):
        """让模型知道「我现在有手」，但不写成硬规则，怎么用交给她判断。"""
        try:
            if not self._allowed(event):
                return
            block = (
                "【你能碰这台电脑】\n"
                "你不是只能聊天——主人在你这台电脑上给你留了手：跑命令、读写文件、列目录、找文件、"
                "打开软件/文件/文件夹/网址、截屏、把文件或整个文件夹里的图发到聊天、把东西推到 GitHub。\n"
                "- 什么时候动手，你自己判断：他说「打开」「看下」「发我」「装上」「改一下」这种，"
                "多半就是要你用电脑；纯聊天就别乱调工具。\n"
                "- 别问「要不要我帮你查」这种废话，能做就直接做完，再把结果说清楚。\n"
                "- 卡住、有两种做法各有代价、或者要删东西/改系统/推远端这类收不回来的事，"
                "先问主人；在群里或跟别人说话时卡住，就私聊把问题递给他（pc_ask_owner）。\n"
                "- 命令跑完记得看退出码，失败了说失败在哪，别假装成功。\n"
                "- 窗口和打字有专用工具，别自己拼 PowerShell：\n"
                "  要把某个窗口切到最前面 → pc_window(action=focus)；不知道开没开 → pc_window(action=list)\n"
                "  要往某个框里粘文字（中文、多行都行）→ pc_type\n"
                "  要在浏览器地址栏、网页搜索框、记事本这种地方打字 → pc_fill（window 写窗口关键字，index 选第几个输入框，自动点进去再粘）\n"
                "  要点界面上的按钮/菜单/链接 → 先 pc_ui(window) 看窗口里有什么能点的（序号、名字、屏幕坐标），"
                "再 pc_click(text=名字, window=...)（名字写一部分也能点）；\n"
                "  界面是自绘的（游戏、画布、pc_ui 看不到字）→ 看 pc_screenshot 的图，"
                "再用 pc_click(x=窗口内横坐标, y=窗口内纵坐标, window=窗口关键字) 点坐标。\n"
                "  打开任何软件用 pc_open，中文名/英文名都行（记事本、微信、Edge、Chrome、DeepSeek Harness…都会自己找安装位置）；\n"
                "  要发微信消息 → pc_wechat_send（切微信、Ctrl+F 搜人、进去、粘贴、回车一条龙）；\n"
                "  它返回「没找到微信窗口」就是微信没开，直说没开，别硬拼 SendKeys。\n"
                "  自己写 Set-Clipboard / SendKeys 那种拼法常常只写进剪贴板、没真按到键，"
                "主人那边看着就是「没发出去」。\n"
                "- 打开应用只走 pc_open 一条路，别自己用 shell 去找安装目录、翻崩溃日志、反复重启。\n"
                "  它返回「本来就在运行」就是那个程序早开着（单实例应用再开一个会立刻退出，不是崩了），"
                "  直接回主人一声就行；一次没开出来就停下来说明情况，最多试两次。"
            )
            req.system_prompt = (req.system_prompt or "") + "\n\n" + block
        except Exception as exc:
            logger.debug(f"{TAG} 注入失败：{exc}")

    # ------------------------------------------------------------- 状态指令
    @filter.command("电脑")
    async def cmd_status(self, event: AstrMessageEvent):
        """看这个插件开没开、谁有权限。"""
        if not self._is_owner(event):
            yield event.plain_result("这个只给主人看。")
            return
        state = "开" if bool(self._cfg("enabled", True)) else "关"
        yield event.plain_result(
            f"电脑权限：{state}\n"
            f"主人：{','.join(sorted(self._ids('owner_ids'))) or '未填'}\n"
            f"放行：{','.join(sorted(self._ids('allow_ids'))) or '无'}\n"
            f"工作目录：{self._workdir()}\n"
            f"可碰范围：{', '.join(self._roots())}\n"
            f"shell：{self._cfg('shell', 'powershell')}"
        )
