"""Запуск оболочки терминала с управляющим PTY.

Скрипт запускается как отдельная программа вместо ``preexec_fn``: uvloop
вызывает ``preexec_fn`` до подмены stdin/stdout/stderr, поэтому
``ioctl(0, TIOCSCTTY)`` в нём падает с ENOTTY (OSError 25), и сессия
терминала не открывается. Здесь fd 0 уже указывает на slave PTY.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import sys
import termios


def attach_controlling_tty(fd: int = 0) -> None:
    """Сделать PTY управляющим терминалом новой сессии (best effort)."""
    # Уже управляющий терминал или не PTY — оболочка всё равно запустится.
    with contextlib.suppress(OSError):
        fcntl.ioctl(fd, termios.TIOCSCTTY, 0)


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        raise SystemExit("usage: launch.py COMMAND [ARGS...]")
    attach_controlling_tty(0)
    os.execvp(args[0], args)


if __name__ == "__main__":
    main()
