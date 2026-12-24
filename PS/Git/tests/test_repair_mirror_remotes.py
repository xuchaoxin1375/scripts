"""repair_mirror_remotes.py 的离线回归测试。

pytest 风格；也可直接运行 `python -X utf8 PS/Git/tests/test_repair_mirror_remotes.py`。
只使用本机 git 与临时目录，不访问网络。
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve()
SCRIPT = HERE.parent.parent / "scripts" / "repair_mirror_remotes.py"


def load_module() -> Any:
    spec = importlib.util.spec_from_file_location("repair_mirror_remotes_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


module = load_module()


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def git_config_all(repo: Path, key: str) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo), "config", "--local", "--get-all", key],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def test_normalize_mirror_prefix() -> None:
    assert module.normalize_mirror_prefix("https://ghproxy.net/") == "https://ghproxy.net"
    assert module.normalize_mirror_prefix("") == ""
    try:
        module.normalize_mirror_prefix("ftp://ghproxy.net")
    except ValueError:
        pass
    else:
        raise AssertionError("非 http(s) 前缀应被拒绝")
    try:
        module.normalize_mirror_prefix("https://ghproxy.net/path")
    except ValueError:
        pass
    else:
        raise AssertionError("带路径的镜像前缀应被拒绝")


def test_rewrite_remote_url() -> None:
    mirrored = "https://gh-proxy.org/https://github.com/example/demo.git/"
    assert module.rewrite_remote_url(mirrored) == "https://github.com/example/demo.git"
    assert module.rewrite_remote_url(mirrored, "https://ghproxy.net/") == (
        "https://ghproxy.net/https://github.com/example/demo.git"
    )
    assert module.rewrite_remote_url("https://github.com/example/demo.git") == "https://github.com/example/demo.git"
    assert module.rewrite_remote_url("https://github.com/example/demo.git", "https://ghproxy.net") == (
        "https://github.com/example/demo.git"
    )
    assert module.rewrite_remote_url("git@github.com:example/demo.git") == "git@github.com:example/demo.git"


def test_repair_remove_update_and_dry_run() -> None:
    if shutil.which("git") is None:
        print("skip: git missing")
        return
    root = Path(tempfile.mkdtemp(prefix="repair-mirror-remotes-"))
    try:
        repo = root / "blogs"
        repo.mkdir()
        assert subprocess.run(["git", "-C", str(repo), "init", "-q"], check=False).returncode == 0
        old_url = "https://gh-proxy.org/https://github.com/example/blogs.git/"
        git(repo, "remote", "add", "origin", old_url)
        git(repo, "config", "--add", "remote.origin.pushurl", old_url)
        git(repo, "config", "--add", "remote.origin.pushurl", "https://gitee.com/example/blogs.git")

        preview = module.repair_root(root, dry_run=True)
        assert len(preview) == 2
        assert git_config_all(repo, "remote.origin.url") == [old_url]

        changes = module.repair_root(root)
        assert len(changes) == 2
        assert git_config_all(repo, "remote.origin.url") == ["https://github.com/example/blogs.git"]
        push_urls = git_config_all(repo, "remote.origin.pushurl")
        assert push_urls == [
            "https://github.com/example/blogs.git",
            "https://gitee.com/example/blogs.git",
        ]

        git(repo, "remote", "set-url", "origin", old_url)
        changes = module.repair_root(repo, mirror_prefix="https://ghproxy.net/")
        assert changes and changes[0]["new"].startswith("https://ghproxy.net/https://github.com/")
        assert git_config_all(repo, "remote.origin.url") == [
            "https://ghproxy.net/https://github.com/example/blogs.git"
        ]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main() -> int:
    tests = [(name, obj) for name, obj in sorted(globals().items()) if name.startswith("test_") and callable(obj)]
    failures = 0
    for name, func in tests:
        try:
            func()
        except AssertionError as error:
            failures += 1
            print(f"FAIL {name}: {error}")
        else:
            print(f"ok   {name}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
