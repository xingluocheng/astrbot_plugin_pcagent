"""astrbot_plugin_pcagent —— 让大肥鱼自己用这台电脑。

平时聊天里她读上下文，判断这件事要不要碰电脑；要就自己挑工具：
执行命令、看文件、写文件、列目录、截屏、把文件发给你、把东西推到 GitHub。
只用主人（或主人放行的人）能触发，别人说话她不会动手。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import File, Image, Plain
from astrbot.api.star import Context, Star, StarTools

TAG = "[pcagent]"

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
        self.shot_dir.mkdir(parents=True, exist_ok=True)
        self._calls: dict[str, list[float]] = {}
        logger.info(f"{TAG} 已加载，工作目录 {self._cfg('workdir', 'D:\\\\')}")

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

    def _gate(self, event: AstrMessageEvent) -> str | None:
        """返回 None 表示放行，否则返回要回给模型的话。"""
        if self._allowed(event):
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

    async def _auto_shot(self, event: AstrMessageEvent, reason: str = "") -> None:
        """干完活自动截一张，私聊发给主人。失败不吭声，不影响主流程。"""
        if not bool(self._cfg("auto_shot_after_command", True)):
            return
        owners = sorted(self._ids("owner_ids"))
        if not owners:
            return
        delay = float(self._cfg("auto_shot_delay", 2.0) or 0)
        if delay > 0:
            await asyncio.sleep(min(delay, 15))
        dst = self.shot_dir / f"auto-{time.strftime('%Y%m%d-%H%M%S')}.png"
        try:
            if not await self._grab(dst):
                return
            line = f"刚做完：{reason}" if reason else "刚做完，看一眼屏幕。"
            for qq in owners:
                await self.context.send_message(
                    f"default:FriendMessage:{qq}",
                    MessageChain([Plain(line), Image.fromFileSystem(str(dst))]),
                )
            logger.info(f"{TAG} 自动截图已发：{dst.name}")
        except Exception as exc:
            logger.debug(f"{TAG} 自动截图失败：{exc}")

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
        await self._auto_shot(event, f"命令 `{command[:60]}`（退出码 {code}）")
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
            await self._auto_shot(event, f"打开了网址 {target}")
            return f"打开网址 {target}（退出码 {code}）{self._tail(text, 300)}"
        try:
            p = self._check_path(target)
            exists = p.exists()
        except Exception:
            p, exists = Path(target), False
        if exists:
            if args:
                code, text = await self._run(
                    f'Start-Process -FilePath "{p}" -ArgumentList "{args}"', timeout=30)
                await self._auto_shot(event, f"打开了 {p.name}")
                return f"已打开 {p} 参数 {args}（退出码 {code}）{self._tail(text, 300)}"
            code, text = await self._run(f'Start-Process -FilePath "{p}"', timeout=30)
            await self._auto_shot(event, f"打开了 {p.name}")
            return f"已打开 {p}（退出码 {code}）{self._tail(text, 300)}"
        cmd = f'Start-Process -FilePath "{target}"'
        if args:
            cmd += f' -ArgumentList "{args}"'
        code, text = await self._run(cmd, timeout=30)
        if code == 0:
            await self._auto_shot(event, f"启动了 {target}")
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
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode())
        except Exception as exc:
            return f"API 上传失败：{exc}"
        return f"已推到 {repo}/{name}：{data.get('commit', {}).get('sha', '?')[:8]}"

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
                "- 命令跑完记得看退出码，失败了说失败在哪，别假装成功。"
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
