"""Run run-wp2hugo.sh against stubs and assert that only a refused argument leaves with 64.

The script runs from a scratch copy, with a stub build_redirects.py in the sibling scripts/. So the export it names is a
constructed path, and nothing reads a real capture. A stub wp2hugo comes ahead of the real one on
PATH. It exits with the status WP2HUGO_STATUS names, so the test sees how the script reports a
converter failing with 64.
"""

import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent.parent

SCRIPT = "capture/run-wp2hugo.sh"

STUBS = {
    "build_redirects.py": '#!/bin/sh\necho "$CAPTURE_ROOT/export.xml"\n',
    "wp2hugo": '#!/bin/sh\nexit "$WP2HUGO_STATUS"\n',
}


@unittest.skipIf(sys.platform == "win32", "the script needs bash and a POSIX shell")
@unittest.skipUnless(shutil.which("bash"), "needs bash")
class RunWp2hugoStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = pathlib.Path(scratch.name)
        capture, scripts, stubs, root, home = (
            base / name for name in ("capture", "scripts", "stubs", "root", "home")
        )
        for directory in (capture, scripts, stubs, root, home):
            directory.mkdir()

        self.script = capture / pathlib.PurePosixPath(SCRIPT).name
        shutil.copy2(REPO / SCRIPT, self.script)
        for name, body in STUBS.items():
            stub = (scripts if name.endswith(".py") else stubs) / name
            stub.write_text(body)
            stub.chmod(0o755)

        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith("CAPTURE_")
        }
        self.env.update(
            CAPTURE_ROOT=str(root),
            HOME=str(home),
            PATH=f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
        )

    def run_with(self, status: int) -> subprocess.CompletedProcess[str]:
        self.env["WP2HUGO_STATUS"] = str(status)
        return subprocess.run(
            ["bash", str(self.script)],
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
            timeout=60,
        )

    def test_converter_success_exits_0(self) -> None:
        result = self.run_with(0)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("WP2HUGO-EXIT-OK", result.stdout)

    def test_converter_failure_keeps_its_status(self) -> None:
        result = self.run_with(3)
        self.assertEqual(3, result.returncode, result.stderr)
        self.assertNotIn("WP2HUGO-EXIT-OK", result.stdout)

    def test_converter_exiting_64_exits_1(self) -> None:
        result = self.run_with(64)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertNotIn("WP2HUGO-EXIT-OK", result.stdout)


if __name__ == "__main__":
    unittest.main()
