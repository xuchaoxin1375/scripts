"""SSH / SCP 调用封装。

要求目标机已配置 SSH 公钥登录（与现有 PowerShell 流程一致）。这里默认
``BatchMode=yes``，密钥不可用时立即失败而不是停在密码提示上；同时设置
连接超时，避免批量部署卡死。
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .errors import PreflightError, StageError
from .logging_utils import StageLogger

SSH_OPTIONS = [
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=15",
    "-o",
    "StrictHostKeyChecking=accept-new",
]
DEFAULT_TIMEOUT = 600.0


@dataclass(frozen=True)
class SshTarget:
    host: str
    user: str = "root"
    port: int = 22

    def __post_init__(self) -> None:
        if not str(self.host).strip():
            raise ValueError("SSH 目标主机为空")
        if not str(self.user).strip():
            raise ValueError("SSH 用户名为空")
        if not 1 <= int(self.port) <= 65535:
            raise ValueError(f"SSH 端口越界：{self.port}")

    @property
    def address(self) -> str:
        return f"{self.user}@{self.host}"

    @property
    def label(self) -> str:
        return f"{self.address}:{self.port}"


@dataclass
class CommandResult:
    code: int
    stdout: list[str]
    stderr: list[str]

    @property
    def output_text(self) -> str:
        return "\n".join(self.stdout + self.stderr).strip()


def require_command(name: str) -> None:
    if not shutil.which(name):
        raise PreflightError(
            f"找不到 {name} 命令；请安装 OpenSSH 客户端并确保 PATH 可用。"
        )


def _decode_lines(lines: Iterable[bytes]) -> list[str]:
    result: list[str] = []
    for raw in lines:
        text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if text:
            result.append(text)
    return result


def _run_streaming(
    command: list[str],
    *,
    logger: StageLogger,
    input_bytes: bytes | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    log_stdout: bool = True,
    log_stderr: bool = True,
) -> CommandResult:
    """执行子进程并逐行转发输出，避免长命令期间终端完全静默。"""
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []

    def _writer() -> None:
        if input_bytes is None or process.stdin is None:
            return
        try:
            process.stdin.write(input_bytes)
            process.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    def _reader(pipe: object, sink: list[str], is_stderr: bool) -> None:
        if pipe is None:
            return
        for raw in iter(pipe.readline, b""):  # type: ignore[attr-defined]
            text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if not text:
                continue
            sink.append(text)
            if is_stderr and log_stderr:
                logger.warning("%s", text)
            elif not is_stderr and log_stdout:
                logger.info("%s", text)

    writer = threading.Thread(target=_writer, daemon=True)
    out_reader = threading.Thread(
        target=_reader, args=(process.stdout, stdout_lines, False), daemon=True
    )
    err_reader = threading.Thread(
        target=_reader, args=(process.stderr, stderr_lines, True), daemon=True
    )
    writer.start()
    out_reader.start()
    err_reader.start()

    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        code = process.wait()
        stderr_lines.append(f"命令超时（{timeout:.0f} 秒），已终止。")
        logger.error("命令超时（%.0f 秒），已终止：%s", timeout, command[0])
    finally:
        writer.join(timeout=2)
        out_reader.join(timeout=5)
        err_reader.join(timeout=5)

    return CommandResult(code=code, stdout=stdout_lines, stderr=stderr_lines)


def check_ssh(target: SshTarget, logger: StageLogger) -> None:
    require_command("ssh")
    result = _run_streaming(
        [
            "ssh",
            *SSH_OPTIONS,
            "-p",
            str(target.port),
            target.address,
            "true",
        ],
        logger=logger,
        timeout=30,
        log_stdout=False,
        log_stderr=False,
    )
    if result.code != 0:
        detail = result.output_text or f"退出码 {result.code}"
        raise PreflightError(f"SSH 预检失败（{target.label}）：{detail}")


def run_ssh_command(
    target: SshTarget,
    command: str,
    logger: StageLogger,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    check: bool = True,
) -> CommandResult:
    require_command("ssh")
    result = _run_streaming(
        [
            "ssh",
            *SSH_OPTIONS,
            "-p",
            str(target.port),
            target.address,
            command,
        ],
        logger=logger,
        timeout=timeout,
    )
    if check and result.code != 0:
        detail = result.output_text or f"退出码 {result.code}"
        raise StageError(f"SSH 命令失败（{target.label}）：{detail}")
    return result


def run_ssh_script(
    target: SshTarget,
    script: str,
    logger: StageLogger,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    check: bool = True,
) -> CommandResult:
    """把脚本通过 stdin 交给远端 ``bash -s``，避免多层引号问题。"""
    require_command("ssh")
    normalized = script.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.endswith("\n"):
        normalized += "\n"
    result = _run_streaming(
        [
            "ssh",
            "-T",
            *SSH_OPTIONS,
            "-p",
            str(target.port),
            target.address,
            "bash -s",
        ],
        logger=logger,
        input_bytes=normalized.encode("utf-8"),
        timeout=timeout,
    )
    if check and result.code != 0:
        detail = result.output_text or f"退出码 {result.code}"
        raise StageError(f"远端脚本失败（{target.label}）：{detail}")
    return result


def upload_file(
    target: SshTarget,
    local_path: str | Path,
    remote_path: str,
    logger: StageLogger,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> None:
    require_command("scp")
    source = Path(local_path).expanduser()
    if not source.exists():
        raise StageError(f"待上传文件不存在：{source}")
    logger.info("上传 %s -> %s:%s", source, target.address, remote_path)
    result = _run_streaming(
        [
            "scp",
            "-q",
            *SSH_OPTIONS,
            "-P",
            str(target.port),
            str(source),
            f"{target.address}:{remote_path}",
        ],
        logger=logger,
        timeout=timeout,
        log_stdout=False,
        log_stderr=True,
    )
    if result.code != 0:
        detail = result.output_text or f"退出码 {result.code}"
        raise StageError(f"SCP 上传失败（{target.label}）：{detail}")
    logger.info("上传完成：%s:%s", target.address, remote_path)


def download_file(
    target: SshTarget,
    remote_path: str,
    local_path: str | Path,
    logger: StageLogger,
    *,
    timeout: float = DEFAULT_TIMEOUT,
) -> Path:
    require_command("scp")
    destination = Path(local_path).expanduser()
    if destination.parent and str(destination.parent) not in ("", "."):
        destination.parent.mkdir(parents=True, exist_ok=True)
    logger.info("下载 %s:%s -> %s", target.address, remote_path, destination)
    result = _run_streaming(
        [
            "scp",
            "-q",
            *SSH_OPTIONS,
            "-P",
            str(target.port),
            f"{target.address}:{remote_path}",
            str(destination),
        ],
        logger=logger,
        timeout=timeout,
        log_stdout=False,
        log_stderr=True,
    )
    if result.code != 0:
        detail = result.output_text or f"退出码 {result.code}"
        raise StageError(f"SCP 下载失败（{target.label}）：{detail}")
    logger.info("下载完成：%s", destination)
    return destination
