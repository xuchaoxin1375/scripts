"""repair_mirror_remotes.py 的离线回归测试。

pytest 风格；也可直接运行 `python -X utf8 PS/Git/tests/test_repair_mirror_remotes.py`。
只使用本机 git 与临时目录，不访问网络。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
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


def test_default_scripts_fetch_urls_bypass_mirror() -> None:
    urls = module.DEFAULT_SCRIPTS_FETCH_URLS
    assert urls[0] == "https://github.com:443/xuchaoxin1375/scripts.git"
    assert "https://gitee.com/xuchaoxin1375/scripts.git" in urls


def test_proxy_resolution_and_git_args() -> None:
    saved = {name: os.environ.get(name) for name in module.PROXY_ENV_NAMES}
    try:
        for name in module.PROXY_ENV_NAMES:
            os.environ.pop(name, None)
        assert module.resolve_proxy_url(None, False) == ""
        assert module.resolve_proxy_url("http://127.0.0.1:7898/", False) == "http://127.0.0.1:7898/"
        assert module.resolve_proxy_url("http://127.0.0.1:7898", True) == ""
        os.environ["HTTPS_PROXY"] = " http://127.0.0.1:7897 "
        assert module.resolve_proxy_url(None, False) == "http://127.0.0.1:7897"
        assert module.resolve_proxy_url(None, True) == ""
        assert module.git_proxy_args("") == []
        assert module.git_proxy_args("", True) == [
            "-c",
            "http.proxy=",
            "-c",
            "https.proxy=",
            "-c",
            "http.https://github.com.proxy=",
            "-c",
            "http.https://gitee.com.proxy=",
        ]
        assert module.git_proxy_args("http://127.0.0.1:7897") == [
            "-c",
            "http.proxy=http://127.0.0.1:7897",
            "-c",
            "https.proxy=http://127.0.0.1:7897",
        ]
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def test_update_scripts_safe_force_and_fallback() -> None:
    if shutil.which("git") is None:
        print("skip: git missing")
        return
    root = Path(tempfile.mkdtemp(prefix="repair-update-scripts-"))
    try:
        repos_root = root / "repos"
        bare = root / "bare.git"
        seed = root / "seed"
        work = repos_root / "scripts"
        assert subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=False).returncode == 0
        assert subprocess.run(["git", "clone", "-q", str(bare), str(seed)], check=False).returncode == 0
        git(seed, "config", "user.email", "test@example.com")
        git(seed, "config", "user.name", "test")
        git(seed, "config", "core.autocrlf", "false")
        seed_marker = seed / "PS" / "RepoSync" / "RepoSync.psm1"
        work_marker = work / "PS" / "RepoSync" / "RepoSync.psm1"
        seed_marker.parent.mkdir(parents=True, exist_ok=True)
        seed_marker.write_text("# v1\n", encoding="utf-8")
        git(seed, "add", "PS/RepoSync/RepoSync.psm1")
        git(seed, "commit", "-q", "-m", "initial")
        git(seed, "push", "-q", "origin", "HEAD:main")
        git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
        assert subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=False).returncode == 0
        git(work, "config", "user.email", "test@example.com")
        git(work, "config", "user.name", "test")
        git(work, "config", "core.autocrlf", "false")

        old_mirror = "https://gh-proxy.org/https://github.com/example/scripts.git/"
        git(work, "remote", "set-url", "origin", old_mirror)
        git(work, "config", "--add", "remote.origin.pushurl", old_mirror)
        git(work, "config", "--add", "remote.origin.pushurl", "https://gitee.com/example/scripts.git")

        # dry-run 不写入 remote，也不执行 fetch。
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = module.main(["--root", str(repos_root), "--update-scripts", "--dry-run"])
        assert rc == 0
        assert "预览：将尝试更新 scripts 仓库" in out.getvalue()
        assert git_config_all(work, "remote.origin.url") == [old_mirror]

        # 远端前进 1 个提交：main 同时修复 remote 并快进 scripts。
        seed_marker.write_text("# v2\n", encoding="utf-8")
        git(seed, "add", "PS/RepoSync/RepoSync.psm1")
        git(seed, "commit", "-q", "-m", "v2")
        git(seed, "push", "-q", "origin", "HEAD:main")
        remote_v2 = git(bare, "rev-parse", "refs/heads/main")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = module.main(
                ["--root", str(repos_root), "--update-scripts", "--fetch-url", bare.as_uri()]
            )
        assert rc == 0, out.getvalue()
        assert "scripts 仓库已更新" in out.getvalue()
        assert git(work, "rev-parse", "HEAD") == remote_v2
        assert git_config_all(work, "remote.origin.url") == ["https://github.com/example/scripts.git"]
        assert git_config_all(work, "remote.origin.pushurl") == [
            "https://github.com/example/scripts.git",
            "https://gitee.com/example/scripts.git",
        ]

        # 未提交改动 + 落后：默认拒绝且不覆盖文件；--force 才重置。
        seed_marker.write_text("# v3\n", encoding="utf-8")
        git(seed, "add", "PS/RepoSync/RepoSync.psm1")
        git(seed, "commit", "-q", "-m", "v3")
        git(seed, "push", "-q", "origin", "HEAD:main")
        remote_v3 = git(bare, "rev-parse", "refs/heads/main")
        work_marker.write_text("# local edit\n", encoding="utf-8")
        try:
            module.update_scripts_repo(work, fetch_urls=[bare.as_uri()])
        except RuntimeError as exc:
            assert "未提交" in str(exc)
        else:
            raise AssertionError("有未提交改动时应拒绝更新")
        assert git(work, "rev-parse", "HEAD") == remote_v2
        assert work_marker.read_text(encoding="utf-8") == "# local edit\n"
        forced = module.update_scripts_repo(work, force=True, fetch_urls=[bare.as_uri()])
        assert forced["status"] == "forced" and forced["behind"] == 1 and forced["ahead"] == 0
        assert git(work, "rev-parse", "HEAD") == remote_v3
        assert work_marker.read_text(encoding="utf-8") == "# v3\n"

        # 分叉：默认拒绝；--force 对齐并丢弃本地提交。
        (work / "local.txt").write_text("local\n", encoding="utf-8")
        git(work, "add", "local.txt")
        git(work, "commit", "-q", "-m", "local")
        seed_marker.write_text("# v4\n", encoding="utf-8")
        git(seed, "add", "PS/RepoSync/RepoSync.psm1")
        git(seed, "commit", "-q", "-m", "v4")
        git(seed, "push", "-q", "origin", "HEAD:main")
        remote_v4 = git(bare, "rev-parse", "refs/heads/main")
        try:
            module.update_scripts_repo(work, fetch_urls=[bare.as_uri()])
        except RuntimeError as exc:
            assert "分叉" in str(exc)
        else:
            raise AssertionError("分叉时应拒绝更新")
        assert git(work, "rev-parse", "HEAD") != remote_v4
        forced = module.update_scripts_repo(work, force=True, fetch_urls=[bare.as_uri()])
        assert forced["status"] == "forced" and forced["ahead"] == 1 and forced["behind"] == 1
        assert git(work, "rev-parse", "HEAD") == remote_v4
        assert not (work / "local.txt").exists()

        # 本地领先远端：默认保留本地提交。
        (work / "ahead.txt").write_text("ahead\n", encoding="utf-8")
        git(work, "add", "ahead.txt")
        git(work, "commit", "-q", "-m", "ahead")
        ahead_sha = git(work, "rev-parse", "HEAD")
        ahead = module.update_scripts_repo(work, fetch_urls=[bare.as_uri()])
        assert ahead["status"] == "local-ahead" and ahead["ahead"] == 1 and ahead["behind"] == 0
        assert git(work, "rev-parse", "HEAD") == ahead_sha

        # 第一条线路失败时回退下一线路，并记录失败原因。
        bad_uri = (root / "missing.git").as_uri()
        tip, used_url, failures = module.fetch_scripts_tip(work, "main", [bad_uri, bare.as_uri()])
        assert tip == remote_v4
        assert used_url == bare.as_uri()
        assert len(failures) == 1 and bad_uri in failures[0]

        # 显式代理参数会作为 git -c 传入；本地 file:// 仍可完成获取。
        tip_proxy, used_proxy, failures_proxy = module.fetch_scripts_tip(
            work,
            "main",
            [bare.as_uri()],
            proxy_url="http://127.0.0.1:9",
        )
        assert tip_proxy == remote_v4 and used_proxy == bare.as_uri() and failures_proxy == []
        tip_no_proxy, used_no_proxy, failures_no_proxy = module.fetch_scripts_tip(
            work,
            "main",
            [bare.as_uri()],
            no_proxy=True,
        )
        assert tip_no_proxy == remote_v4 and used_no_proxy == bare.as_uri() and failures_no_proxy == []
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
