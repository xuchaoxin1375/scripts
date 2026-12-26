"""修复或更新本机 Git 仓库 remote 中的嵌套 GitHub 镜像前缀，并可按需升级旧版 scripts 仓库。

做什么
    扫描 --root 一层子目录中的 Git 仓库（或 --root 本身是仓库），只修改本机 git 配置：
    - 默认移除 origin 与 origin.pushurl 中形如 https://<旧镜像>/https://github.com/... 的镜像前缀，
      恢复为 https://github.com/...；
    - 指定 --mirror-prefix 时，把已有镜像前缀替换为新前缀（仅临时过渡；已是原站 URL 的不加前缀）；
    - 保留 gitee 等非 GitHub 推送地址；不提交、不修改工作区。
    - 加 --update-scripts 时，在修复 remote 后更新根目录下的 scripts 仓库：依次尝试
      https://github.com:443/...（绕过 includeIf/insteadOf 镜像改写）与 gitee 获取远端；
      --proxy/--no-proxy 控制本次 git 获取是否走代理（默认读取 HTTPS_PROXY/HTTP_PROXY/ALL_PROXY）；
      默认只快进并拒绝覆盖本地改动、本地提交或分叉，--force 才 reset --hard 丢弃已跟踪改动与本地提交。

不做什么
    不改 .inc、github-mirror.json 或环境变量，不推送；未加 --update-scripts 时不执行 fetch、不修改工作区，
    加 --update-scripts 时只更新 scripts 仓库，不处理其他仓库的代码更新，不处理 SSH 或非 GitHub 远端。

用法
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --dry-run
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --mirror-prefix https://ghproxy.net --dry-run
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --update-scripts --dry-run
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --update-scripts
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --update-scripts --force
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --update-scripts --proxy http://127.0.0.1:7897
    python3 -X utf8 PS/Git/scripts/repair_mirror_remotes.py --dry-run

    --root 省略时默认 Windows 为 C:/repos，Linux/macOS 为 ~/repos。
    在线获取本脚本、旧设备引导与代理示例见 PS/docs/Deploy-Guide.md 的「旧版本修复与升级」。
    退出码：0 成功（含无需修改/已是最新）；1 路径、git 调用、更新被拒绝等运行错误；2 参数错误。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

MIRRORED_GITHUB_RE = re.compile(
    r"^https?://[^/\s]+/(?P<target>https?://github\.com/.+)$",
    re.IGNORECASE,
)
MIRROR_PREFIX_RE = re.compile(r"^https?://[^/\s]+$", re.IGNORECASE)

DEFAULT_SCRIPTS_FETCH_URLS = (
    "https://github.com:443/xuchaoxin1375/scripts.git",
    "https://gitee.com/xuchaoxin1375/scripts.git",
)
PROXY_ENV_NAMES = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)


def resolve_proxy_url(explicit: str | None, no_proxy: bool) -> str:
    if no_proxy:
        return ""
    if explicit and explicit.strip():
        return explicit.strip()
    for name in PROXY_ENV_NAMES:
        value = (os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def git_proxy_args(proxy_url: str, no_proxy: bool = False) -> list[str]:
    if no_proxy:
        return [
            "-c",
            "http.proxy=",
            "-c",
            "https.proxy=",
            "-c",
            "http.https://github.com.proxy=",
            "-c",
            "http.https://gitee.com.proxy=",
        ]
    if not proxy_url:
        return []
    return ["-c", f"http.proxy={proxy_url}", "-c", f"https.proxy={proxy_url}"]


def configure_stdio() -> None:
    """尽量固定 UTF-8 输出，减少 Windows 重定向时的乱码。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


def default_root() -> Path:
    if os.name == "nt":
        return Path("C:/repos")
    return Path.home() / "repos"


def normalize_mirror_prefix(value: str | None) -> str:
    text = (value or "").strip().rstrip("/")
    if not text:
        return ""
    if not MIRROR_PREFIX_RE.match(text):
        raise ValueError(f"镜像前缀必须是 http(s)://host[:port] 形式：{value}")
    return text


def rewrite_remote_url(url: str, mirror_prefix: str = "") -> str:
    """移除嵌套镜像前缀，或替换为 mirror_prefix；非镜像形式的 URL 原样返回。"""
    text = (url or "").strip()
    if not text:
        return text
    target: str | None = None
    current = text
    while True:
        match = MIRRORED_GITHUB_RE.match(current)
        if not match:
            break
        target = match.group("target").rstrip("/")
        current = target
    if target is None:
        return text
    if not mirror_prefix:
        return target
    return f"{mirror_prefix.rstrip('/')}/{target}"


def run_git(
    repo: Path,
    *args: str,
    timeout: int = 30,
    proxy_url: str = "",
    no_proxy: bool = False,
) -> subprocess.CompletedProcess[str]:
    env = dict(
        os.environ,
        GIT_TERMINAL_PROMPT="0",
        GIT_HTTP_LOW_SPEED_LIMIT="1000",
        GIT_HTTP_LOW_SPEED_TIME="20",
    )
    if no_proxy:
        for name in PROXY_ENV_NAMES:
            env.pop(name, None)
    command = ["git", "-C", str(repo), *git_proxy_args(proxy_url, no_proxy), *args]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=timeout,
        check=False,
    )


def get_first_config(repo: Path, key: str) -> str:
    proc = run_git(repo, "config", "--local", "--get", key)
    if proc.returncode != 0:
        return ""
    for line in proc.stdout.splitlines():
        value = line.strip()
        if value:
            return value
    return ""


def get_all_config(repo: Path, key: str) -> list[str]:
    proc = run_git(repo, "config", "--local", "--get-all", key)
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def discover_repos(root: Path) -> list[Path]:
    if (root / ".git").exists():
        return [root]
    repos: list[Path] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name.lower()):
        if entry.is_dir() and (entry / ".git").exists():
            repos.append(entry)
    return repos


def apply_git_change(repo: Path, *args: str, label: str) -> None:
    proc = run_git(repo, *args)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"git {label} 失败（退出码 {proc.returncode}）：{detail}")


def repair_repo(repo: Path, mirror_prefix: str = "", dry_run: bool = False) -> list[dict[str, str]]:
    changes: list[dict[str, str]] = []
    origin = get_first_config(repo, "remote.origin.url")
    if origin:
        new_origin = rewrite_remote_url(origin, mirror_prefix)
        if new_origin != origin:
            changes.append({"repo": str(repo), "key": "remote.origin.url", "old": origin, "new": new_origin})
            if not dry_run:
                apply_git_change(repo, "remote", "set-url", "origin", new_origin, label="remote set-url origin")

    push_urls = get_all_config(repo, "remote.origin.pushurl")
    if push_urls:
        new_push_urls = [rewrite_remote_url(url, mirror_prefix) for url in push_urls]
        if new_push_urls != push_urls:
            for old, new in zip(push_urls, new_push_urls):
                if old != new:
                    changes.append(
                        {"repo": str(repo), "key": "remote.origin.pushurl", "old": old, "new": new}
                    )
            if not dry_run:
                apply_git_change(
                    repo,
                    "config",
                    "--local",
                    "--unset-all",
                    "remote.origin.pushurl",
                    label="config --unset-all remote.origin.pushurl",
                )
                unique_push_urls: list[str] = []
                for url in new_push_urls:
                    if url not in unique_push_urls:
                        unique_push_urls.append(url)
                for url in unique_push_urls:
                    apply_git_change(
                        repo,
                        "config",
                        "--local",
                        "--add",
                        "remote.origin.pushurl",
                        url,
                        label="config --add remote.origin.pushurl",
                    )
    return changes


def repair_root(root: Path, mirror_prefix: str = "", dry_run: bool = False) -> list[dict[str, str]]:
    root = root.expanduser()
    if not root.is_dir():
        raise ValueError(f"root 目录不存在或不是目录：{root}")
    if shutil.which("git") is None:
        raise RuntimeError("未找到 git 命令")
    repos = discover_repos(root)
    if not repos:
        return []
    changes: list[dict[str, str]] = []
    for repo in repos:
        changes.extend(repair_repo(repo, mirror_prefix=mirror_prefix, dry_run=dry_run))
    return changes


def is_scripts_repo(path: Path) -> bool:
    return (path / ".git").exists() and (path / "PS" / "RepoSync" / "RepoSync.psm1").is_file()


def resolve_scripts_repo(root: Path) -> Path:
    root = root.expanduser()
    if is_scripts_repo(root):
        return root
    candidate = root / "scripts"
    if is_scripts_repo(candidate):
        return candidate
    raise ValueError(f"未找到 scripts 仓库：{candidate} 不存在或缺少 PS/RepoSync/RepoSync.psm1")


def git_output(repo: Path, *args: str, timeout: int = 30) -> str:
    proc = run_git(repo, *args, timeout=timeout)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} 失败（退出码 {proc.returncode}）：{detail}")
    return proc.stdout.strip()


def tracked_dirty_count(repo: Path) -> int:
    proc = run_git(repo, "-c", "core.quotepath=false", "status", "--porcelain", "--untracked-files=no")
    if proc.returncode != 0:
        return 0
    return sum(1 for line in proc.stdout.splitlines() if line.strip())


def short_sha(repo: Path, commit: str) -> str:
    if not commit:
        return ""
    try:
        return git_output(repo, "rev-parse", "--short", commit)
    except RuntimeError:
        return commit[:7]


def fetch_scripts_tip(
    repo: Path,
    branch: str,
    fetch_urls: list[str],
    proxy_url: str = "",
    no_proxy: bool = False,
) -> tuple[str, str, list[str]]:
    failures: list[str] = []
    target_ref = f"refs/remotes/origin/{branch}"
    for url in fetch_urls:
        try:
            proc = run_git(
                repo,
                "fetch",
                url,
                f"refs/heads/{branch}:{target_ref}",
                timeout=180,
                proxy_url=proxy_url,
                no_proxy=no_proxy,
            )
        except subprocess.TimeoutExpired:
            failures.append(f"{url}：超时")
            continue
        if proc.returncode != 0:
            lines = [
                line.strip()
                for line in ((proc.stderr or "") + "\n" + (proc.stdout or "")).splitlines()
                if line.strip()
            ]
            detail = lines[-1] if lines else f"退出码 {proc.returncode}"
            failures.append(f"{url}：{detail}")
            continue
        try:
            fetch_head = git_output(repo, "rev-parse", "--verify", "FETCH_HEAD")
            remote_tip = git_output(repo, "rev-parse", "--verify", target_ref)
        except RuntimeError as exc:
            failures.append(f"{url}：无法核对获取结果（{exc}）")
            continue
        if not fetch_head or fetch_head != remote_tip:
            failures.append(f"{url}：FETCH_HEAD 与 {target_ref} 不一致")
            continue
        return remote_tip, url, failures
    detail = "；".join(failures) if failures else "没有可用地址"
    raise RuntimeError(f"获取 scripts 远端失败（分支 {branch}）：{detail}")


def update_scripts_repo(
    repo: Path,
    branch: str = "main",
    force: bool = False,
    fetch_urls: list[str] | None = None,
    proxy_url: str = "",
    no_proxy: bool = False,
) -> dict[str, Any]:
    urls = list(fetch_urls) if fetch_urls else list(DEFAULT_SCRIPTS_FETCH_URLS)
    old_head_proc = run_git(repo, "rev-parse", "--verify", "HEAD")
    old_head = old_head_proc.stdout.strip() if old_head_proc.returncode == 0 else ""
    dirty_count = tracked_dirty_count(repo)
    tip, used_url, failures = fetch_scripts_tip(
        repo,
        branch,
        urls,
        proxy_url=proxy_url,
        no_proxy=no_proxy,
    )
    result: dict[str, Any] = {
        "status": "",
        "old": old_head,
        "new": tip,
        "source": used_url,
        "fetch_failures": failures,
        "dirty_count": dirty_count,
        "ahead": 0,
        "behind": 0,
    }
    if old_head == tip:
        if force:
            apply_git_change(repo, "reset", "--hard", f"refs/remotes/origin/{branch}", label=f"reset --hard origin/{branch}")
            result["status"] = "forced-up-to-date"
        else:
            result["status"] = "up-to-date"
        return result

    counts = git_output(repo, "rev-list", "--left-right", "--count", f"HEAD...refs/remotes/origin/{branch}")
    parts = counts.split()
    if len(parts) != 2:
        raise RuntimeError(f"无法解析与远端的提交差异：{counts}")
    ahead, behind = int(parts[0]), int(parts[1])
    result["ahead"] = ahead
    result["behind"] = behind

    if force:
        apply_git_change(repo, "reset", "--hard", f"refs/remotes/origin/{branch}", label=f"reset --hard origin/{branch}")
        result["status"] = "forced"
        return result
    if ahead > 0 and behind == 0:
        result["status"] = "local-ahead"
        return result
    if ahead > 0 and behind > 0:
        raise RuntimeError(
            f"scripts 仓库与远端分叉（本地领先 {ahead} 个提交、落后 {behind} 个提交），未更新；"
            "确认丢弃本地提交后加 --force。"
        )
    if dirty_count > 0:
        raise RuntimeError(
            f"scripts 仓库有 {dirty_count} 个已跟踪文件未提交，且落后远端 {behind} 个提交，未更新；"
            "请先提交或执行 git stash，确认丢弃改动后加 --force。"
        )
    apply_git_change(repo, "merge", "--ff-only", f"refs/remotes/origin/{branch}", label=f"merge --ff-only origin/{branch}")
    result["status"] = "updated"
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repair_mirror_remotes.py",
        description=(
            "移除或多个 git 仓库 origin/pushurl 中的 GitHub 嵌套镜像前缀；"
            "默认恢复原站 URL，或用 --mirror-prefix 临时替换为新的镜像前缀。"
            "加 --update-scripts 时另行把 scripts 仓库更新到远端最新。"
        ),
    )
    parser.add_argument(
        "--root",
        metavar="DIR",
        help="父目录或单个 git 仓库目录；省略时 Windows 为 C:/repos，其他平台为 ~/repos",
    )
    parser.add_argument(
        "--mirror-prefix",
        metavar="URL",
        help="把已有镜像前缀替换为该 http(s)://host 前缀（仅临时过渡；省略则移除前缀）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只打印将要修改的配置与 scripts 更新计划，不写入、不执行 fetch",
    )
    parser.add_argument(
        "--update-scripts",
        action="store_true",
        help="修复 remote 后更新 scripts 仓库；默认只快进，拒绝覆盖本地改动、本地提交与分叉",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="与 --update-scripts 配合：reset --hard 丢弃 scripts 仓库已跟踪改动与本地提交",
    )
    parser.add_argument(
        "--branch",
        default="main",
        metavar="NAME",
        help="与 --update-scripts 配合：scripts 仓库目标分支（默认 main）",
    )
    parser.add_argument(
        "--fetch-url",
        action="append",
        metavar="URL",
        help=(
            "与 --update-scripts 配合：覆盖获取地址，可重复指定并依次尝试"
            "（默认直连 https://github.com:443/... 后回退 gitee）"
        ),
    )
    parser.add_argument(
        "--proxy",
        metavar="URL",
        help="与 --update-scripts 配合：经该 HTTP(S) 代理获取；未指定时读取 HTTPS_PROXY/HTTP_PROXY/ALL_PROXY",
    )
    parser.add_argument(
        "--no-proxy",
        action="store_true",
        help="与 --update-scripts 配合：忽略 --proxy 与代理环境变量",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.force and not args.update_scripts:
        parser.error("--force 只能与 --update-scripts 一起使用")
    try:
        mirror_prefix = normalize_mirror_prefix(args.mirror_prefix)
    except ValueError as exc:
        parser.error(str(exc))
    root = Path(args.root).expanduser() if args.root else default_root()
    proxy_url = resolve_proxy_url(args.proxy, args.no_proxy) if args.update_scripts else ""
    mode = f"更新镜像前缀 -> {mirror_prefix}" if mirror_prefix else "移除镜像前缀（恢复原站 URL）"
    print(f"根目录：{root}")
    proxy_text = "；代理已启用" if proxy_url else ""
    print(f"模式：{mode}{'（预览，不写入）' if args.dry_run else ''}{proxy_text}")
    try:
        changes = repair_root(root, mirror_prefix=mirror_prefix, dry_run=args.dry_run)
        scripts_repo = resolve_scripts_repo(root) if args.update_scripts else None
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    prefix = "[dry-run] " if args.dry_run else ""
    for change in changes:
        repo_name = Path(change["repo"]).name
        print(f"{prefix}{repo_name} {change['key']}: {change['old']} -> {change['new']}")
    if args.dry_run:
        print(f"预览：将修改 {len(changes)} 条配置（未写入）。")
        if scripts_repo is not None:
            dirty = tracked_dirty_count(scripts_repo)
            print(f"预览：将尝试更新 scripts 仓库：{scripts_repo}（分支 {args.branch}，默认只快进）。")
            if dirty > 0 and not args.force:
                print(f"预览：该仓库有 {dirty} 个已跟踪文件未提交；未加 --force 时实际执行会拒绝更新。")
        return 0
    if changes:
        print(f"已修改 {len(changes)} 条配置。")
    else:
        print("无需修改。")
    if scripts_repo is None:
        return 0
    try:
        result = update_scripts_repo(
            scripts_repo,
            branch=args.branch,
            force=args.force,
            fetch_urls=args.fetch_url,
            proxy_url=proxy_url,
            no_proxy=args.no_proxy,
        )
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    for failure in result["fetch_failures"]:
        print(f"获取失败（已回退下一线路）：{failure}", file=sys.stderr)
    old_short = short_sha(scripts_repo, result["old"])
    new_short = short_sha(scripts_repo, result["new"])
    source = result["source"]
    status = result["status"]
    if status == "up-to-date":
        dirty = int(result["dirty_count"])
        note = f"；本地有 {dirty} 个已跟踪文件未提交，保持不动" if dirty > 0 else ""
        print(f"scripts 仓库已是远端最新（{new_short}，来源 {source}{note}）。")
    elif status == "forced-up-to-date":
        print(f"scripts 仓库已是远端最新（{new_short}，来源 {source}），工作区已按 --force 重置。")
    elif status == "local-ahead":
        print(f"scripts 仓库远端没有新提交（{new_short}）；本地领先远端 {result['ahead']} 个提交，保持不动。")
    elif status == "updated":
        print(f"scripts 仓库已更新：{old_short} → {new_short}（来源 {source}，更新 {result['behind']} 个提交）。")
    elif status == "forced":
        print(
            f"scripts 仓库已强制对齐远端：{old_short} → {new_short}"
            f"（来源 {source}，更新 {result['behind']} 个提交，丢弃 {result['ahead']} 个本地提交）。"
        )
    print(
        "下一步：重新打开终端并执行 init 加载新版模块，然后执行 "
        "Update-ReposesConfiged -NoMirror 更新其余仓库；"
        "若普通 git 命令仍走失效镜像，执行 Update-GitMirrorConfig -Prefix '' 强制直连。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
