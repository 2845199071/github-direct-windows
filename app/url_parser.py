"""GitHub 链接解析：把用户粘贴的各种链接/仓库名解析成可直接下载的文件或附件清单。"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from dataclasses import dataclass, field

from app import netcore


class ResolveError(Exception):
    """面向用户的解析错误（消息可直接显示在界面上）。"""


@dataclass
class Asset:
    name: str
    url: str
    size: int = 0
    kind: str = "asset"  # asset | source
    filename: str = ""   # 保存到本地时使用的文件名（为空则用 name）


@dataclass
class ResolveResult:
    kind: str  # "file" | "choices"
    url: str = ""
    filename: str = ""
    title: str = ""
    assets: list[Asset] = field(default_factory=list)
    note: str = ""


# ---------------- 纯文本解析（不联网） ----------------

_SHORT_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$")
_GITHUB_HOSTS = {"github.com", "www.github.com"}


def _base_name(path: str) -> str:
    seg = urllib.parse.unquote(path.rstrip("/").rsplit("/", 1)[-1])
    return seg or "download.bin"


def _direct(url: str, filename: str = "") -> ResolveResult:
    if not filename:
        u = urllib.parse.urlsplit(url)
        filename = _base_name(u.path)
    return ResolveResult(kind="file", url=url, filename=filename)


def _parse_archive(owner: str, repo: str, segs: list[str]) -> ResolveResult:
    # /archive/refs/heads/main.zip  |  /archive/main.tar.gz
    rest = segs[:]
    if not rest:
        raise ResolveError("仓库打包链接不完整")
    last = rest[-1]
    fmt, ext = ("zip", ".zip")
    if last.endswith(".zip"):
        rest[-1] = last[:-4]
    elif last.endswith(".tar.gz"):
        fmt, ext = ("tar.gz", ".tar.gz")
        rest[-1] = last[:-7]
    else:
        raise ResolveError("仅支持 .zip / .tar.gz 的仓库打包链接")
    ref = "/".join(p for p in rest if p)
    if not ref:
        raise ResolveError("仓库打包链接缺少分支或标签")
    short = ref.rsplit("/", 1)[-1]
    url = f"https://codeload.github.com/{owner}/{repo}/{fmt}/{ref}"
    return _direct(url, f"{repo}-{short}{ext}")


def _parse_github_url(u: urllib.parse.SplitResult) -> ResolveResult | None:
    segs = [urllib.parse.unquote(s) for s in u.path.split("/") if s]
    if len(segs) < 2:
        return None
    owner, repo, rest = segs[0], segs[1], segs[2:]
    if not rest:
        return ResolveResult(kind="choices", title=f"{owner}/{repo}")

    head = rest[0]
    if head == "releases":
        # /releases/download/<tag>/<asset...>
        if len(rest) >= 4 and rest[1] == "download":
            tag = rest[2]
            asset_path = "/".join(rest[3:])
            url = f"https://github.com/{owner}/{repo}/releases/download/{tag}/{asset_path}"
            return _direct(url, rest[-1])
        tag = ""
        if len(rest) >= 3 and rest[1] == "tag":
            tag = "/".join(rest[2:])
        return ResolveResult(kind="choices", title=f"{owner}/{repo}", note=f"tag:{tag}" if tag else "")
    if head == "archive":
        return _parse_archive(owner, repo, rest[1:])
    if head == "blob" and len(rest) >= 3:
        ref, path = rest[1], rest[2:]
        url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{'/'.join(path)}"
        return _direct(url, path[-1])
    if head == "raw" and len(rest) >= 3:
        ref, path = rest[1], rest[2:]
        url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{'/'.join(path)}"
        return _direct(url, path[-1])
    if head in ("tree", "commits", "issues", "pull", "pulls", "actions", "wiki", "discussions", "stargazers"):
        raise ResolveError("这是仓库的页面链接，不是文件。请直接粘贴仓库地址下载 ZIP，或进入 Releases 复制附件链接。")
    # 其它未知路径：当作仓库名处理（可能带尾随子路径），给出可操作提示
    return ResolveResult(kind="choices", title=f"{owner}/{repo}")


def parse_input(text: str) -> ResolveResult:
    """解析用户输入（不联网）。返回 kind=file 或 kind=choices（需联网列出附件）。"""
    raw = (text or "").strip().strip('"').strip("'")
    if not raw:
        raise ResolveError("请输入 GitHub 链接或 仓库名（如 owner/repo）")

    # 1) owner/repo 简写（不能带协议、不能是文件名）
    if raw.count("/") == 1 and "://" not in raw and not raw.lower().endswith((".zip", ".tar.gz")):
        m = _SHORT_RE.match(raw)
        if m:
            return ResolveResult(kind="choices", title=f"{m.group(1)}/{m.group(2)}")

    url = raw
    if "://" not in url:
        url = "https://" + url
    u = urllib.parse.urlsplit(url)
    host = (u.hostname or "").lower()
    if u.scheme.lower() == "http" and (host in _GITHUB_HOSTS or host.endswith("githubusercontent.com")):
        u = u._replace(scheme="https")

    if host in _GITHUB_HOSTS:
        res = _parse_github_url(u)
        if res is None:
            raise ResolveError("无法识别的 GitHub 链接，请粘贴仓库地址、Release 附件链接或文件链接")
        return res

    if host in ("codeload.github.com", "raw.githubusercontent.com", "gist.githubusercontent.com",
                "objects.githubusercontent.com", "release-assets.githubusercontent.com",
                "github-releases.githubusercontent.com", "media.githubusercontent.com"):
        if host == "codeload.github.com":
            parts = [p for p in u.path.split("/") if p]
            # /owner/repo/zip/refs/heads/main 或 /owner/repo/tar.gz/refs/tags/v1.0
            if len(parts) >= 4 and parts[2] in ("zip", "tar.gz"):
                ref = parts[-1]
                fmt = parts[2]
                return _direct(urllib.parse.urlunsplit(u), f"{parts[1]}-{ref}.{fmt}")
        return _direct(urllib.parse.urlunsplit(u))

    if host.endswith(".githubusercontent.com"):
        return _direct(urllib.parse.urlunsplit(u))

    if host == "gist.github.com":
        parts = [p for p in u.path.split("/") if p]
        if len(parts) >= 2:
            gist_id = parts[1]
            return _direct(f"https://gist.github.com/{gist_id}/archive/HEAD.zip", f"gist-{gist_id}.zip")
        raise ResolveError("无法识别的 Gist 链接")

    raise ResolveError("只支持 GitHub 相关链接（github.com / raw.githubusercontent.com / codeload.github.com 等）")


# ---------------- 联网解析（GitHub API） ----------------

def _refresh_api_ip() -> None:
    """API 连接失败时重新探测 api.github.com 的优选 IP。"""
    try:
        from app import ip_probe

        oc = ip_probe.probe_domain("api.github.com")
        if oc.best is not None:
            ip_probe.get_cache().update(oc)
    except Exception:
        pass


def _api_get(path: str, timeout: float = 12.0, allow_404: bool = False):
    url = path if path.startswith("http") else "https://api.github.com" + path
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": netcore.UA,
    }
    last_exc: Exception | None = None
    body = b""
    status = 0
    for attempt in range(3):
        try:
            with netcore.request(url, headers=headers, timeout=timeout) as r:
                status = r.status
                body = r.read()
            break
        except Exception as exc:
            last_exc = exc
            if attempt < 2:
                _refresh_api_ip()
                time.sleep(0.3 * (attempt + 1))
                continue
            raise ResolveError(f"连接 GitHub API 失败：{exc}") from exc
    else:  # pragma: no cover
        raise ResolveError(f"连接 GitHub API 失败：{last_exc}")

    if status == 404 and allow_404:
        return None
    if status == 404:
        raise ResolveError("仓库或版本不存在（请检查拼写），也可能是私有仓库")
    if status in (403, 429):
        raise ResolveError("GitHub API 访问受限（未登录时每小时限 60 次），请稍后再试")
    if status != 200:
        raise ResolveError(f"GitHub API 返回异常（HTTP {status}）")
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except Exception as exc:
        raise ResolveError(f"GitHub API 返回了无法解析的内容：{exc}") from exc


def _fmt_size(n: int) -> str:
    if n <= 0:
        return ""
    v = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return ""


def _assets_from_release(rel: dict) -> list[Asset]:
    out: list[Asset] = []
    for a in rel.get("assets") or []:
        url = a.get("browser_download_url") or ""
        if not url:
            continue
        out.append(Asset(name=str(a.get("name") or "asset.bin"), url=url, size=int(a.get("size") or 0)))
    return out


def _resolve_repo_choices(owner: str, repo: str, tag: str = "") -> ResolveResult:
    info = _api_get(f"/repos/{owner}/{repo}")
    branch = str(info.get("default_branch") or "main") if isinstance(info, dict) else "main"
    title = f"{owner}/{repo}"
    assets: list[Asset] = [
        Asset(
            name=f"源码 ZIP（{branch} 分支）",
            url=f"https://codeload.github.com/{owner}/{repo}/zip/refs/heads/{branch}",
            size=0,
            kind="source",
            filename=f"{repo}-{branch}.zip",
        )
    ]
    note = ""
    if tag:
        rel = _api_get(f"/repos/{owner}/{repo}/releases/tags/{urllib.parse.quote(tag, safe='')}", allow_404=True)
        if rel is None:
            raise ResolveError(f"没有找到标签为 {tag} 的 Release")
    else:
        rel = _api_get(f"/repos/{owner}/{repo}/releases/latest", allow_404=True)
    if isinstance(rel, dict) and rel.get("assets"):
        rel_assets = _assets_from_release(rel)
        assets.extend(rel_assets)
        note = f"最新版本 {rel.get('tag_name', '')} · {len(rel_assets)} 个附件"
        title = f"{owner}/{repo}  {rel.get('tag_name', '')}"
    else:
        note = "该仓库没有 Release 附件，可下载源码 ZIP"
    return ResolveResult(kind="choices", title=title, assets=assets, note=note)


def resolve(text: str) -> ResolveResult:
    """解析输入；仓库/Release 页面会联网查询附件清单。"""
    parsed = parse_input(text)
    if parsed.kind == "file":
        return parsed
    title = parsed.title
    if "/" not in title:
        raise ResolveError("无法识别的仓库名")
    owner, repo = title.split("/", 1)
    tag = ""
    if parsed.note.startswith("tag:"):
        tag = parsed.note[4:]
    return _resolve_repo_choices(owner, repo, tag)


__all__ = ["Asset", "ResolveResult", "ResolveError", "parse_input", "resolve", "fmt_size"]
