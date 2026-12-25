"""The interrupt handling and the atomic write the scripts here share.

SIGINT and SIGTERM take one path: the script unwinds, names the signal, and dies by it.
"""

import contextlib
import os
import pathlib
import signal
import sys
from collections.abc import Callable
from types import FrameType


def install_handlers(
    received: list[int],
) -> Callable[[int, FrameType | None], None]:
    def on_signal(signum: int, frame: FrameType | None) -> None:
        if received or (frame is not None and frame.f_code is on_signal.__code__):
            return
        received.append(signum)
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    # A SIGINT inherited as ignored stays ignored.
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    return on_signal


def run(main: Callable[[], int]) -> tuple[int, int]:
    """Return the exit status and the signal that interrupted the run, or zero."""
    received: list[int] = []
    try:
        install_handlers(received)
        return main(), 0
    except KeyboardInterrupt:
        signum = received[0] if received else signal.SIGINT
        with contextlib.suppress(OSError):
            sys.stdout.flush()
        # Stderr, since a caller may capture stdout as data.
        with contextlib.suppress(OSError):
            print(f"Interrupted by {signal.Signals(signum).name}.", file=sys.stderr)
        return 128 + signum, signum


def finish(status: int, signum: int) -> None:
    """End the process, by the interrupting signal where there was one."""
    # A late signal then ends the process by itself, with no traceback.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    if signal.getsignal(signal.SIGINT) is not signal.SIG_IGN:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
    if not signum:
        sys.exit(status)
    with contextlib.suppress(OSError):
        sys.stdout.flush()
    with contextlib.suppress(OSError):
        sys.stderr.flush()
    if sys.platform == "win32":
        sys.exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    sys.exit(status)


def replace(path: pathlib.Path, data: bytes, prefix: str) -> None:
    """Write through a scratch file, so the path holds either its old bytes or the new ones."""
    scratch = path.with_name(f"{prefix}{path.name}")
    try:
        scratch.write_bytes(data)
        os.replace(scratch, path)
    finally:
        scratch.unlink(missing_ok=True)
