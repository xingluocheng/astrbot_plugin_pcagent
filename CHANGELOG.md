# 更新日志

> 版本历史只此一处。README 不再单独维护一份。

## 1.0.3 — 2026-12-12

### 新增：干完活自己拍一张

- `pc_shell` 跑完命令、`pc_open` 打开软件之后，自动截一张屏，私聊发到主人 QQ
- 截图前面挂一句"刚做完：命令 `xxx`（退出码 0）"，一眼能看出是这次操作
- 新增 `auto_shot_after_command`（默认开）和 `auto_shot_delay`（默认 2 秒，范围 0–15）
- 延迟是为了拍得到窗口：不等的直接抓，慢软件还在加载，截到的还是桌面
- 截图落在 `data/plugin_data/astrbot_plugin_pcagent/shots/auto-*.png`
- 截图失败只写 debug 日志，不影响命令本身返回

### 为什么加这两秒

一开始是命令返回后立刻抓屏，测出来打开记事本、浏览器这类要几百毫秒才画完窗口的，
截到的是一片干净桌面——看着像什么都没发生。加了 2 秒缓冲之后，窗口、对话框、
命令输出都落在画面里了。慢一点的软件还能往上调。

## 1.0.2 — 2026-12-12

### 新增：手伸得更长了

- `pc_open`：打开程序、文件、文件夹、网址，等于双击；能带参数
- `pc_find`：按文件名全盘找东西，支持 `*.log`、`*大肥鱼*.png` 这类通配符，按时间倒序
- `pc_send_folder`：把一个文件夹里的图片或文件成批发出去，默认挑新的、大的，最多 9 个
- `pc_send_file` 识别到目录时自动转成成批发，不用另挑工具

### 调整：权限全放开

- `allowed_roots` 默认改成留空 = 不限。原来默认锁在 `D:\` 和用户目录，读个
  `C:\Windows\win.ini` 都会被拒，实际用起来天天撞墙
- 危险命令拦截（`diskpart`、`bcdedit`、格式化）改成配置项 `block_dangerous`，默认**关**
- 每分钟工具调用上限 20 → 30

### 修复

- `pc_find` 的输出被 PowerShell 的 `-f` 格式化拼坏了，返回一串 `0.0M 2 0`，
  改成字符串拼接 + 按 `|` 切分，现在能正确显示大小和时间
- `pc_open` 带参数时 `Start-Process "cmd" /c exit` 报
  `A positional parameter cannot be found that accepts argument 'exit'`，
  改成 `-FilePath` + `-ArgumentList`

## 1.0.1 — 2026-12-12

### 新增：让她知道"自己有手"

- `on_llm_request` 注入一段能力说明：能跑命令、读写文件、找文件、开软件、截屏、
  发文件、推 GitHub
- 写的是判断原则不是硬规则：能做就直接做完，纯聊天别乱调工具，卡住就问主人
- 在群里或跟别人说话卡住时，用 `pc_ask_owner` 私聊把问题递到主人手上

### 修复

- `File(name=p.name, file=str(p))`：只给 `file` 会
  `TypeError: File.__init__() missing 1 required positional argument: 'name'`，
  发普通文件直接崩，图片走 `Image` 没这问题所以一开始没发现

## 1.0.0 — 2026-12-12

### 首版

给她一双手，能碰这台电脑。不用记指令，平时聊天里她自己判断要不要用。

- `pc_shell`：执行命令（默认 PowerShell），拿回输出和退出码
- `pc_read_file`：读文本文件，日志、配置、代码
- `pc_write_file`：写 / 追加文件，父目录自动建
- `pc_list_dir`：列目录，带大小和修改时间
- `pc_send_file`：把文件发到当前聊天，图片当图片发
- `pc_screenshot`：截屏发过去
- `pc_github_publish`：git add/commit/push，或调 API 上传单文件
- `pc_ask_owner`：拿不定主意时私下问主人

### 门禁

- 只有 `owner_ids`（主人）和 `allow_ids`（额外放行）能触发，别人说话她不动手
- 单条命令默认 120 秒超时，超时掐进程，返回退出码 124
- 输出超过 6000 字掐中间留头尾，不把上下文塞爆
- 每会话每分钟调用上限，防止一轮里连环调工具刷屏
- 发文件默认 100 MB 上限
- `/电脑` 看开关、放行名单、工作目录、可碰范围

### 已知取舍

- 命令执行在 `powershell -NoProfile -NonInteractive` 里，交互式程序（要你按键的那种）
  会卡住直到超时；要交互就用 `pc_open` 开个窗口
- 截图抓的是整个虚拟桌面（多显示器会拼在一起），不是单个窗口
- `pc_github_publish` 走 git 时用的是仓库自己的凭据；走 API 上传单文件才用配置里的 token
