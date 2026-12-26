# GitHubDirect v1.0.0

面向 Windows 10/11 的 GitHub 域名解析优选与多线程下载工具。

## 主要特性

- **访问加速**：对 7 个 GitHub 核心域名逐个做真实 TLS 握手、证书校验与 GET 正文读取，选最快可用 IP 写入 hosts 受管区块；只改动本程序自己的区块，写入前自动备份，点「停止加速」可恢复系统默认解析。
- **线路健康守护**：加速开启期间每 30 秒巡检 github.com 线路，连续 2 次失效自动重新优选并更新 hosts。
- **多线程直连下载器**：忽略系统代理与代理环境变量，支持 Range 分段、断点续传、暂停/继续/重试/取消、失败自动换 IP 重试。
- **链接解析**：支持 `owner/repo`、Release 页面、附件直链、仓库源码 ZIP、`/blob/`、`/raw/` 等常见形式。

## 使用

1. 下载 `GitHubDirect-v1.0.0-win64.zip` 并解压（保持 `GitHubDirect.exe` 与 `_internal` 同目录）。
2. 双击 `GitHubDirect.exe`；点「一键加速」时可弹出 UAC，确认后写入 hosts（或右键以管理员身份运行）。
3. 浏览器新开标签页/重启后访问 GitHub；不需要时点「停止加速」撤销 hosts 修改。

## 已知限制

- 仅支持 GitHub 官方域名与公开资源；不是 VPN 或通用代理，不绕过鉴权，不加速其他网站。
- 未登录 GitHub API 每小时限 60 次（仅影响仓库/Release 列表解析，直链下载不受影响）。
- 若某条线路被整体阻断，换 IP 也无法连通；开 VPN 时建议先「停止加速」。

完整说明见 [README.md](README.md)。
