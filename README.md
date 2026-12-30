# GitHub直连（桌面版）

解决国内访问 GitHub 慢、打不开、下载龟速的问题：**优选可用 IP 直连** + **多线程断点续传下载器**。
纯 Python 标准库网络实现 + PySide6 界面，无第三方代理依赖，开箱即用。

## 它解决什么问题

| 现象 | 原因 | 本程序的做法 |
| --- | --- | --- |
| 浏览器打开 github.com 一直转圈 / 超时 | 系统 DNS 把 github.com 解析到不可用 IP | 从 GitHub 官方 IP 段 + DoH + 候选池中逐个**真实 TLS 握手 + 证书校验 + HTTP 探测**，选最快可用 IP 写入 hosts |
| 下载 Release 附件只有几十 KB/s | 单线程 + 走慢速系统代理或被污染的线路 | 全程忽略代理直连，按 Range 分段多线程下载，断点续传，失败自动换 IP 重试 |
| 浏览器/工具走本地代理反而更慢 | 系统代理或 `HTTP_PROXY` 环境变量指向慢节点 | 下载器完全不读代理配置，直接连接；界面会显示 hosts 是否生效 |

## 功能

- **访问加速**：一键检测 `github.com`、`api.github.com`、`raw.githubusercontent.com`、`codeload.github.com`、`objects.githubusercontent.com`、`github.githubassets.com`、`avatars.githubusercontent.com` 的最快 IP，写入系统 hosts，**只维护本程序自己的区块**（`# >>> GitHubDirect BEGIN >>>` … `# <<< GitHubDirect END <<<`），不改动你的其它 hosts 内容；加速中可随时点「停止加速」撤销并恢复系统默认解析。
- **真实可用才算数**：优选时对每个候选 IP 发起真实 GET 并读到正文（只回 200 响应头但正文卡死的节点会被淘汰，避免"显示已生效但浏览器仍超时"）。
- **线路健康守护（自动切换）**：加速开启期间每 30 秒检查 hosts 里的 github.com 线路；连续 2 次失效会自动重新优选并更新 hosts（未以管理员运行时会弹一次 UAC），浏览器无需手动处理。
- **写入前先备份**：`%LOCALAPPDATA%\GitHubDirect\hosts_backups\` 最多保留最近 10 份。
- **一键恢复**：只移除本程序的区块并刷新 DNS 缓存。
- **网站测速（加速前后对比）**：随时测量访问各网站的延迟（含 DNS / TCP / TLS / 首字节耗时分解，悬停查看）；点「一键加速」自动先测加速前基准，hosts 生效后自动测加速后并显示降低多少 ms / 百分比；支持输入任意自定义网址单独测速，加速前、停止加速后也能随时手动点「测速」。
- **下载**：支持粘贴以下任意形式
  - `owner/repo` 或 `https://github.com/owner/repo`（自动列出最新 Release 附件 + 源码 ZIP 供勾选）
  - `https://github.com/owner/repo/releases/tag/vX.Y.Z`（列出该版本附件）
  - Release 附件直链 `/releases/download/.../xxx.zip`
  - 仓库源码包 `/archive/refs/heads/main.zip`（自动改走 `codeload.github.com`）
  - 单文件 `.../blob/分支/路径`、`.../raw/...`、`raw.githubusercontent.com/...`
- **多线程 + 断点续传**：默认 8 线程（可调 1~16），支持暂停/继续/重试/取消/移除；关闭程序后再次添加同一链接可从断点继续。
- **下载器自愈**：缓存的优选 IP 失效时自动回落系统 DNS、并重新探测该域名最快 IP。
- **任务面板**：进度、速度、剩余时间、保存位置，完成后一键打开文件。
- **系统托盘常驻**：关闭窗口后程序转入后台（任务栏右下角通知区域显示图标），加速、线路守护与下载任务继续运行；托盘图标可恢复窗口，右键菜单支持一键加速、停止加速、卸载、退出。Win11 若图标被折叠，点任务栏「^」把本程序设为「始终显示」。
- **一键卸载**：底栏「卸载程序」按钮经二次确认后，先停止加速并恢复 hosts，再自动删除当前运行的程序目录与数据目录（`%LOCALAPPDATA%\GitHubDirect`）。

## 使用

1. 双击 `dist\GitHubDirect\GitHubDirect.exe`。
2. **访问加速**：点「一键加速」→ 等待 10~30 秒优选完成 → 弹出 UAC 时点「是」→ 表格状态变为「已生效」，右上角显示「已加速 · hosts 生效中」。之后浏览器重新打开 GitHub 即可（如仍慢，重启浏览器或新开标签页）。
   - 拒绝 UAC 也不影响下载：程序会给出提示，下载器本身已经按优选 IP 直连；也可以右键 exe「以管理员身份运行」后再点一次。
3. **下载**：粘贴链接或仓库名 → 点「解析并下载」→ 若是仓库/Release 页面，在弹出的清单里勾选要下的文件 → 开始多线程下载。
4. 不需要时点「停止加速」即可撤销 hosts 修改、恢复系统默认解析（只影响 hosts，不影响本程序内下载器的直连加速）。`停止加速` 仅在加速开启时可点。
5. 点窗口右上角「×」只是**隐藏到托盘**，程序和加速守护继续在后台运行；要彻底退出请右键托盘图标 →「退出（保留加速）」；要连同程序文件一起清除请点底栏「卸载程序」并二次确认。

> 仅支持 Windows 10/11。私有仓库、需要登录的链接不支持（仅公开资源）。

## 目录结构

```
GitHubDirect/
├─ app/
│  ├─ main.py            入口（含提权辅助模式 --apply-hosts / --restore-hosts）
│  ├─ ui_main.py         主界面（加速面板、下载面板、任务卡片、附件选择框）
│  ├─ theme.py           界面样式
│  ├─ netcore.py         直连 TLS（固定 IP + 保留 SNI/证书校验）、重定向、DoH
│  ├─ ip_probe.py        候选 IP 收集（官方 meta / DoH / 系统 DNS）、测速探测、缓存
│  ├─ latency.py         网站访问延迟测量（DNS/TCP/TLS/首字节分解，加速前后对比）
│  ├─ hosts_manager.py   hosts 受管区块读写、备份、恢复、提权、刷新 DNS
│  ├─ url_parser.py      GitHub 链接解析与 API 查询
│  ├─ downloader.py      多线程分段下载引擎（Range / 断点续传 / 失败自愈）
│  └─ config.py          路径与设置（数据均存于 %LOCALAPPDATA%\GitHubDirect）
├─ build/                PyInstaller 配置与版本信息
├─ resources/            图标
├─ tools/                图标生成、自检、界面截屏等开发脚本
├─ build_exe.cmd         一键打包脚本（GBK 编码）
└─ requirements.txt
```

## 开发与自检

```bat
pip install -r requirements.txt
python app/main.py                  :: 源码运行
python tools/smoke_test.py          :: 自检：hosts 逻辑 / 链接解析 / 优选 IP / 真实下载 / 断点续传
python tools/smoke_test.py --offline   :: 只跑离线逻辑测试
python tools/ui_shot.py             :: 真实界面截屏
python tools/ui_flow_test.py        :: 用临时 hosts 跑完「一键加速→写入→停止加速」流程（不动真实 hosts）
python tools/exe_check.py           :: 验证打包产物（辅助模式 + 启动截屏）
build_exe.cmd                       :: 打包到 dist\GitHubDirect\
```

## 常见问题

- **「一键加速」后浏览器还是慢？** hosts 只影响新解析；浏览器有 DNS 缓存，请重启浏览器或新开标签页。若系统代理（Windows 设置 → 代理）指向了很慢的节点，访问 github.com 仍可能受其影响，本程序的 hosts 优选无法绕过浏览器显式代理。
- **提示「GitHub API 访问受限」？** 未登录调用 GitHub API 每小时限 60 次（按出口 IP 计），稍后再试即可。直接粘贴 Release 附件直链下载不经过 API。
- **提示「需要管理员权限」？** 写系统 hosts 必须管理员权限。可右键 exe →「以管理员身份运行」，或按提示手动把表格里的优选 IP 填到 hosts。
- **会改坏我的 hosts 吗？** 不会。只增删自己的区块；写入前自动备份；点「停止加速」即回到原样。
- **怎么卸载？** 点底栏「卸载程序」→「确认卸载」：会自动先停止加速恢复 hosts，然后删除程序目录与 `%LOCALAPPDATA%\GitHubDirect`。也可手动先点「停止加速」再删文件夹。
- **为什么首次点「一键加速」要十几秒？** 需要对每个候选 IP 做真实 TLS 握手并验证响应是否来自对应服务（例如把 github.com 的 IP 填给 api.github.com 会 301，必须淘汰），失败候选多时耗时会长一些；接口数据会缓存 24 小时。

## 下载预编译版

从 [Releases](https://github.com/2845199071/github-direct-windows/releases/latest) 下载最新版 `GitHubDirect-v1.0.3-win64.zip`，解压后双击 `GitHubDirect.exe`。`_internal` 文件夹必须与 exe 在同一目录。

## 数据与隐私

- 不收集、不上传任何数据；唯一的写入位置是系统 hosts（按你的授权）与 `%LOCALAPPDATA%\GitHubDirect\`（设置、日志、IP 缓存、hosts 备份）。
- 内置的候选 IP 均来自 GitHub 官方公开信息（`https://api.github.com/meta` 与公开任播地址），所有优选结果都经真实 HTTPS 证书校验后才会采用。

## 边界与合规说明

- **不是 VPN / 代理 / 翻墙工具**：不建隧道、不转发任意流量、不修改系统代理、不监听端口、不装驱动或服务；只对 7 个 GitHub 官方域名做 DNS/IP 优选与直连下载。
- 打开 VPN 前建议先点「停止加速」，避免 hosts 解析与 VPN 路由/劫持 DNS 冲突；程序内置下载器始终忽略系统代理直连。
- 仅能改善 GitHub 域名的连通性；若线路被整体阻断，换 IP 也无效。仅支持公开资源，不支持私有仓库、不绕过登录鉴权。
- 请遵守所在网络的管理规定与适用法律，勿用于访问依法受限的内容。
