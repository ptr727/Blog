"""Tests for `scripts/interrupt.py`."""

import pathlib
import signal
import sys
import unittest
from types import FrameType
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import interrupt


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
