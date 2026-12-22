"""本地运行时：命令执行、进程/服务、nginx、hosts 与目录复制。

所有外部命令通过 :class:`CommandRunner` 执行，便于测试替换；实际环境直接调用
``mysql`` / ``mysqldump`` / ``nginx`` / ``zstd`` 等可执行文件，不依赖 PowerShell。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections.abc import Iterable
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from ..errors import StageError
from ..logging_utils import StageLogger


class CommandRunner:
    """执行外部命令并统一日志与错误处理。"""

    def __init__(self, logger: StageLogger):
        self.logger = logger

    def run(
        self,
        args: Iterable[object],
        *,
        check: bool = True,
        ok_codes: set[int] | None = None,
        capture: bool = True,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        input_text: str | None = None,
        input_file: str | Path | None = None,
        stdout_path: str | Path | None = None,
        log_label: str = "",
    ) -> subprocess.CompletedProcess[bytes]:
        command = [str(item) for item in args]
        label = log_label or " ".join(command)
        self.logger.debug("执行命令：%s", label)
        merged_env = os.environ.copy()
        if env:
            merged_env.update({str(k): str(v) for k, v in env.items()})

        try:
            with ExitStack() as stack:
                if input_file is not None:
                    stdin_arg: Any = stack.enter_context(open(str(input_file), "rb"))
                    input_data = None
                else:
                    input_data = (
                        input_text.encode("utf-8")
                        if input_text is not None
                        else None
                    )
                    stdin_arg = (
                        subprocess.DEVNULL
                        if input_data is None and stdout_path is not None
                        else None
                    )
                if stdout_path is not None:
                    target = Path(stdout_path).expanduser()
                    if target.parent and str(target.parent) not in ("", "."):
                        target.parent.mkdir(parents=True, exist_ok=True)
                    stdout_arg: Any = stack.enter_context(open(target, "wb"))
                else:
                    stdout_arg = subprocess.PIPE if capture else None

                completed = subprocess.run(
                    command,
                    stdin=stdin_arg if input_text is None else None,
                    input=input_data,
                    stdout=stdout_arg,
                    stderr=subprocess.PIPE if capture else None,
                    cwd=str(cwd) if cwd else None,
                    env=merged_env,
                    check=False,
                )
        except FileNotFoundError as exc:
            raise StageError(
                f"找不到可执行程序：{command[0]}；请安装并加入 PATH，或通过参数/环境变量指定路径。"
            ) from exc
        except OSError as exc:
            raise StageError(f"执行命令失败：{label}（{exc}）") from exc

        ok = completed.returncode == 0
        if ok_codes is not None:
            ok = completed.returncode in ok_codes
        stderr_text = ""
        if capture and completed.stderr:
            stderr_text = completed.stderr.decode("utf-8", errors="replace").strip()
        if not ok and check:
            detail = stderr_text
            if not detail and capture and completed.stdout:
                detail = completed.stdout.decode("utf-8", errors="replace").strip()
            suffix = f"：{detail}" if detail else ""
            raise StageError(
                f"命令失败（退出码 {completed.returncode}）：{label}{suffix}"
            )
        return completed


class SystemRuntime:
    """系统级操作实现；测试中可用子类或同接口对象替换。"""

    def __init__(self, runner: CommandRunner):
        self.runner = runner
        self.logger = runner.logger

    # ---------------- 进程与服务 ----------------
    def process_running(self, name: str) -> bool:
        image = name if name.lower().endswith(".exe") else f"{name}.exe"
        if os.name == "nt":
            try:
                completed = self.runner.run(
                    ["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH", "/FO", "CSV"],
                    check=False,
                    capture=True,
                    log_label=f"tasklist {image}",
                )
            except StageError:
                return False
            output = (completed.stdout or b"").decode("utf-8", errors="replace")
            return any(
                line.lower().startswith(f'"{image.lower()}"')
                for line in output.splitlines()
            )
        try:
            completed = self.runner.run(
                ["pgrep", "-x", name.removesuffix(".exe")],
                check=False,
                capture=True,
                log_label=f"pgrep {name}",
            )
        except StageError:
            return False
        return completed.returncode == 0

    def stop_processes(self, name: str) -> None:
        image = name if name.lower().endswith(".exe") else f"{name}.exe"
        if os.name == "nt":
            self.runner.run(
                ["taskkill", "/IM", image, "/F"],
                check=False,
                capture=True,
                log_label=f"taskkill {image}",
            )
        else:
            self.runner.run(
                ["pkill", "-x", name.removesuffix(".exe")],
                check=False,
                capture=True,
                log_label=f"pkill {name}",
            )

    def start_process(
        self,
        args: Iterable[object],
        *,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.Popen[bytes]:
        command = [str(item) for item in args]
        self.logger.debug("启动后台进程：%s", " ".join(command))
        merged_env = os.environ.copy()
        if env:
            merged_env.update({str(k): str(v) for k, v in env.items()})
        try:
            kwargs: dict[str, Any] = {
                "cwd": str(cwd) if cwd else None,
                "env": merged_env,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "stdin": subprocess.DEVNULL,
            }
            if os.name == "nt":
                kwargs["creationflags"] = (
                    getattr(subprocess, "DETACHED_PROCESS", 0)
                    | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            else:
                kwargs["start_new_session"] = True
            return subprocess.Popen(command, **kwargs)
        except FileNotFoundError as exc:
            raise StageError(f"找不到可执行程序：{command[0]}") from exc
        except OSError as exc:
            raise StageError(f"启动进程失败：{' '.join(command)}（{exc}）") from exc

    @staticmethod
    def _service_command(args: list[str]) -> list[str]:
        if os.name == "nt":
            return ["sc.exe", *args]
        return ["systemctl", *args]

    def start_mysql_service(self) -> bool:
        """尝试启动本地 MySQL 服务；成功或已运行时返回 True。"""
        if self.process_running("mysqld"):
            return True
        candidates: list[str] = []
        if os.name == "nt":
            query = self.runner.run(
                ["sc.exe", "query", "type=", "service", "state=", "all"],
                check=False,
                capture=True,
                log_label="sc.exe query services",
            )
            output = (query.stdout or b"").decode("utf-8", errors="replace")
            for match in re.finditer(r"SERVICE_NAME:\s*(\S+)", output):
                name = match.group(1)
                if "mysql" in name.lower() or "mariadb" in name.lower():
                    candidates.append(name)
            for name in candidates:
                self.logger.info("尝试启动 MySQL 服务：%s", name)
                self.runner.run(
                    ["sc.exe", "start", name],
                    check=False,
                    capture=True,
                    log_label=f"sc.exe start {name}",
                )
                time.sleep(0.5)
                if self.process_running("mysqld"):
                    return True
        else:
            for unit in ("mysql", "mysqld", "mariadb"):
                result = self.runner.run(
                    ["systemctl", "start", unit],
                    check=False,
                    capture=True,
                    log_label=f"systemctl start {unit}",
                )
                if result.returncode == 0 and self.process_running("mysqld"):
                    return True
        return self.process_running("mysqld")

    # ---------------- nginx ----------------
    @staticmethod
    def _nginx_exe(settings: Any) -> str:
        nginx_home = getattr(settings, "nginx_home", None)
        explicit = getattr(settings, "nginx_exe", "") or ""
        if explicit:
            return explicit
        if nginx_home:
            candidate = Path(nginx_home) / "nginx.exe"
            if os.name == "nt" and candidate.exists():
                return str(candidate)
            candidate_posix = Path(nginx_home) / "nginx"
            if candidate_posix.exists():
                return str(candidate_posix)
        return "nginx"

    def ensure_nginx(self, settings: Any, *, force: bool = False) -> None:
        if self.process_running("nginx"):
            if not force:
                self.logger.debug("nginx 进程已在运行。")
                return
            self.logger.warning("强制停止并重启 nginx ...")
            self.stop_processes("nginx")
        self.cleanup_invalid_vhosts(getattr(settings, "nginx_vhosts_dir", None))
        exe = self._nginx_exe(settings)
        nginx_home = getattr(settings, "nginx_home", None)
        nginx_conf = getattr(settings, "nginx_conf", None)
        args: list[object] = [exe]
        if nginx_home:
            args += ["-p", str(nginx_home)]
        if nginx_conf:
            args += ["-c", str(nginx_conf)]
        check_args = [*args, "-t"]
        self.runner.run(check_args, cwd=nginx_home or None, log_label="nginx -t")
        self.start_process(args, cwd=nginx_home or None)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.process_running("nginx"):
                self.logger.info("nginx 已启动。")
                return
            time.sleep(0.2)
        raise StageError("nginx 启动失败：未检测到 nginx 进程，请检查配置和错误日志。")

    def reload_nginx(self, settings: Any, *, force: bool = False) -> None:
        self.cleanup_invalid_vhosts(getattr(settings, "nginx_vhosts_dir", None))
        if force:
            self.ensure_nginx(settings, force=True)
            return
        exe = self._nginx_exe(settings)
        nginx_home = getattr(settings, "nginx_home", None)
        nginx_conf = getattr(settings, "nginx_conf", None)
        args: list[object] = [exe]
        if nginx_conf and nginx_home:
            args += ["-p", str(nginx_home), "-c", str(nginx_conf)]
        args += ["-s", "reload"]
        result = self.runner.run(
            args,
            check=False,
            cwd=nginx_home or None,
            log_label="nginx -s reload",
        )
        if result.returncode != 0:
            detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
            raise StageError(f"nginx reload 失败（退出码 {result.returncode}）：{detail}")
        self.logger.info("nginx 已重载。")

    def ensure_services(self, settings: Any, *, force_nginx: bool = False) -> None:
        self.ensure_nginx(settings, force=force_nginx)
        if not self.start_mysql_service():
            raise StageError(
                "MySQL 服务未运行且自动启动失败；请先启动本地 MySQL 服务后重试。"
            )
        self.ensure_xp_cgi(settings)

    def ensure_xp_cgi(self, settings: Any) -> None:
        cgi_port = getattr(settings, "cgi_port", 0) or 0
        if not cgi_port:
            return
        if self.process_running("xp.cn_cgi"):
            self.logger.debug("xp.cn_cgi 进程已在运行。")
            return
        xp_cgi = getattr(settings, "xp_cgi_path", None)
        php_cgi = getattr(settings, "php_cgi_path", None)
        if not xp_cgi or not Path(xp_cgi).is_file():
            raise StageError(
                f"未找到 xp.cn_cgi 可执行文件：{xp_cgi or '(未配置)'}；"
                "请配置 PHPSTUDY_HOME 或 --xp-cgi-path。"
            )
        if not php_cgi or not Path(php_cgi).is_file():
            raise StageError(
                f"未找到 php-cgi 可执行文件：{php_cgi or '(未配置)'}；"
                "请配置 php_home 或 --php-cgi-path。"
            )
        self.logger.info("启动 xp.cn_cgi（端口 %s）...", cgi_port)
        self.start_process(
            [xp_cgi, php_cgi, str(cgi_port), "1+16"],
            cwd=Path(xp_cgi).parent,
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if self.process_running("xp.cn_cgi"):
                return
            time.sleep(0.2)
        raise StageError("xp.cn_cgi 启动失败：未检测到进程。")

    # ---------------- nginx vhost 清理 ----------------
    _ROOT_LINE = re.compile(
        r"^\s*root\s+(?:\"([^\"]+)\"|'([^']+)'|([^\s;]+))\s*;", re.MULTILINE
    )

    @classmethod
    def _vhost_root(cls, path: Path) -> str:
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            return ""
        match = cls._ROOT_LINE.search(text)
        if not match:
            return ""
        return (match.group(1) or match.group(2) or match.group(3) or "").strip()

    def find_invalid_vhosts(
        self, vhosts_dir: str | Path | None
    ) -> list[tuple[Path, str]]:
        if not vhosts_dir:
            return []
        directory = Path(vhosts_dir)
        if not directory.is_dir():
            return []
        invalid: list[tuple[Path, str]] = []
        for item in sorted(directory.glob("*.conf")):
            root = self._vhost_root(item)
            if not root:
                continue
            if not Path(root).exists():
                invalid.append((item, root))
        return invalid

    def cleanup_invalid_vhosts(self, vhosts_dir: str | Path | None) -> list[Path]:
        removed: list[Path] = []
        for item, root in self.find_invalid_vhosts(vhosts_dir):
            try:
                item.unlink()
                removed.append(item)
                self.logger.warning(
                    "移除无效 vhost：%s（站点目录不存在：%s）", item, root
                )
            except OSError as exc:
                self.logger.warning("移除无效 vhost 失败：%s（%s）", item, exc)
        return removed

    # ---------------- hosts ----------------
    @staticmethod
    def _hosts_regex(domain: str) -> re.Pattern[str]:
        return re.compile(
            rf"(?<![\w.-]){re.escape(domain.strip())}(?![\w.-])", re.IGNORECASE
        )

    @staticmethod
    def _read_hosts(path: Path) -> str:
        return path.read_bytes().decode("utf-8", errors="surrogateescape")

    @staticmethod
    def _write_hosts(path: Path, content: str) -> None:
        path.write_bytes(content.encode("utf-8", errors="surrogateescape"))

    def has_host_domain(self, path: str | Path, domain: str) -> bool:
        hosts = Path(path).expanduser()
        if not hosts.is_file():
            return False
        return bool(self._hosts_regex(domain).search(self._read_hosts(hosts)))

    def add_host_domain(
        self,
        path: str | Path,
        domain: str,
        *,
        ip: str = "127.0.0.1",
        force: bool = False,
    ) -> bool:
        hosts = Path(path).expanduser()
        text = self._read_hosts(hosts) if hosts.is_file() else ""
        if not force and text and self._hosts_regex(domain).search(text):
            self.logger.warning("hosts 已存在域名映射，跳过：%s", domain)
            return False
        if text and not text.endswith("\n"):
            text += "\n"
        text += f"{ip}  {domain}\n"
        self._write_hosts(hosts, text)
        self.logger.info("已写入 hosts：%s  %s", ip, domain)
        return True

    def find_hosts_lines(
        self, path: str | Path, domains: Iterable[str]
    ) -> list[str]:
        hosts = Path(path).expanduser()
        if not hosts.is_file():
            return []
        patterns = [self._hosts_regex(domain) for domain in domains if domain]
        lines = self._read_hosts(hosts).splitlines()
        return [
            line
            for line in lines
            if any(pattern.search(line) for pattern in patterns)
        ]

    def remove_host_domains(
        self, path: str | Path, domains: Iterable[str]
    ) -> list[str]:
        hosts = Path(path).expanduser()
        if not hosts.is_file():
            return []
        patterns = [self._hosts_regex(domain) for domain in domains if domain]
        if not patterns:
            return []
        original = self._read_hosts(hosts)
        kept: list[str] = []
        removed: list[str] = []
        for line in original.splitlines(keepends=True):
            if any(pattern.search(line) for pattern in patterns):
                removed.append(line.rstrip("\r\n"))
            else:
                kept.append(line)
        if removed:
            self._write_hosts(hosts, "".join(kept))
            for line in removed:
                self.logger.info("已从 hosts 移除：%s", line)
        return removed

    # ---------------- 目录复制 ----------------
    def copy_tree(self, source: str | Path, destination: str | Path) -> None:
        src = Path(source)
        dst = Path(destination)
        dst.mkdir(parents=True, exist_ok=True)
        robocopy = shutil.which("robocopy") if os.name == "nt" else None
        if robocopy:
            self.runner.run(
                [
                    robocopy,
                    str(src),
                    str(dst),
                    "/E",
                    "/MT:32",
                    "/NFL",
                    "/NDL",
                    "/NJH",
                    "/NJS",
                    "/NP",
                    "/R:2",
                    "/W:1",
                ],
                check=True,
                ok_codes=set(range(8)),
                capture=True,
                log_label=f"robocopy {src} -> {dst}",
            )
            return
        shutil.copytree(src, dst, dirs_exist_ok=True)
