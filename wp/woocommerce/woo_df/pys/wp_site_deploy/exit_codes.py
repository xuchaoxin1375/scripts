"""进程退出码约定。

argparse 自身用 2 表示命令行参数错误，因此激活超时使用 3，避免与用法错误混淆。
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_ARGUMENT_ERROR = 2
EXIT_ACTIVATION_TIMEOUT = 3
EXIT_INTERRUPTED = 130
