"""修复或更新本机 Git 仓库 remote 中的嵌套 GitHub 镜像前缀。

做什么
    扫描 --root 一层子目录中的 Git 仓库（或 --root 本身是仓库），只修改本机 git 配置：
    - 默认移除 origin 与 origin.pushurl 中形如 https://<旧镜像>/https://github.com/... 的镜像前缀，
      恢复为 https://github.com/...；
    - 指定 --mirror-prefix 时，把已有镜像前缀替换为新前缀（仅临时过渡；已是原站 URL 的不加前缀）；
    - 保留 gitee 等非 GitHub 推送地址；不提交、不修改工作区。

不做什么
    不改 .inc、github-mirror.json 或环境变量，不执行 fetch/push；镜像选择由
    Update-GitMirrorConfig / gitm 等命令管理，不处理 SSH 或非 GitHub 远端。

用法
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --dry-run
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos
    python -X utf8 PS/Git/scripts/repair_mirror_remotes.py --root C:/repos --mirror-prefix https://ghproxy.net --dry-run
    python3 -X utf8 PS/Git/scripts/repair_mirror_remotes.py --dry-run

    --root 省略时默认 Windows 为 C:/repos，Linux/macOS 为 ~/repos。
    退出码：0 成功（含无需修改）；1 路径、git 调用等运行错误；2 参数错误。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIRRORED_GITHUB_RE = re.compile(
    r"^https?://[^/\s]+/(?P<target>https?://github\.com/.+)$",
    re.IGNORECASE,
)
MIRROR_PREFIX_RE = re.compile(r"^https?://[^/\s]+$", re.IGNORECASE)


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


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=30,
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repair_mirror_remotes.py",
        description=(
            "移除或多个 git 仓库 origin/pushurl 中的 GitHub 嵌套镜像前缀；"
            "默认恢复原站 URL，或用 --mirror-prefix 临时替换为新的镜像前缀。"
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
        help="只打印将要修改的配置，不写入",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        mirror_prefix = normalize_mirror_prefix(args.mirror_prefix)
    except ValueError as exc:
        parser.error(str(exc))
    root = Path(args.root).expanduser() if args.root else default_root()
    mode = f"更新镜像前缀 -> {mirror_prefix}" if mirror_prefix else "移除镜像前缀（恢复原站 URL）"
    print(f"根目录：{root}")
    print(f"模式：{mode}{'（预览，不写入）' if args.dry_run else ''}")
    try:
        changes = repair_root(root, mirror_prefix=mirror_prefix, dry_run=args.dry_run)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    prefix = "[dry-run] " if args.dry_run else ""
    for change in changes:
        repo_name = Path(change["repo"]).name
        print(f"{prefix}{repo_name} {change['key']}: {change['old']} -> {change['new']}")
    if args.dry_run:
        print(f"预览：将修改 {len(changes)} 条配置（未写入）。")
    elif changes:
        print(f"已修改 {len(changes)} 条配置。")
    else:
        print("无需修改。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
