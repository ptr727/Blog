"""Tests for `scripts/interrupt.py`."""

import pathlib
import signal
import subprocess
import sys
import unittest
from types import FrameType
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import interrupt


class ExitTests(unittest.TestCase):
    def test_uninterrupted_run_exits_with_what_main_returned(self) -> None:
        for status in (0, 1, 2):
            driver = (
                "import sys; sys.path.insert(0, sys.argv[1]); import interrupt; "
                f"interrupt.finish(*interrupt.run(lambda: {status}))"
            )
            with self.subTest(status=status):
                done = subprocess.run(
                    [sys.executable, "-c", driver, str(SCRIPTS)],
                    check=False,
                    capture_output=True,
                    timeout=30,
                )
                self.assertEqual((done.returncode, done.stderr), (status, b""))


class HandlerTests(unittest.TestCase):
    def test_handler_records_the_first_signal_when_interrupted_in_itself(self) -> None:
        with (
            mock.patch.object(signal, "signal") as install,
            mock.patch.object(
                signal,
                "getsignal",
                return_value=signal.default_int_handler,
            ),
        ):
            received: list[int] = []
            on_signal = interrupt.install_handlers(received)
        self.assertEqual(install.call_count, 2)
        nested: list[int] = []

        def hook(frame: FrameType, event: str, _arg: object) -> None:
            if event == "call" and frame.f_code is on_signal.__code__:
                sys.setprofile(None)
                nested.append(1)
                on_signal(signal.SIGTERM, frame)

        previous = sys.getprofile()
        sys.setprofile(hook)
        try:
            with self.assertRaises(KeyboardInterrupt):
                on_signal(signal.SIGINT, None)
        finally:
            sys.setprofile(previous)
        self.assertEqual(nested, [1])
        self.assertEqual(received, [signal.SIGINT])
        on_signal(signal.SIGTERM, None)
        self.assertEqual(received, [signal.SIGINT])


if __name__ == "__main__":
    unittest.main()
