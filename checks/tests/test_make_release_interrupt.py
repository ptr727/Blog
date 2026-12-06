"""Signal make-release.sh mid-run and assert it leaves the deploy root as it found it.

The script runs from a scratch copy of the files it sources, with its own git history, so the build
writes nothing into this checkout. The deploy root, the environment file, and the home directory
are scratch too, so no real deploy root and no file under the real home is ever read. Stubs stand
in for hugo, uv, and rsync. The stub named by HANG_AT records its process ID and then blocks, so
the signal lands at a known step rather than at whatever the timing gives.
"""

import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent.parent

COPIED = ("deploy/make-release.sh", "lib/fleet/sh/secrets.sh")

PREVIOUS = "releases/previous"

STUBS = {
    "hugo": """#!/bin/sh
if [ "$1" = config ]; then
    echo "baseurl = 'https://example.invalid/'"
    exit 0
fi
mkdir -p public
echo '<html></html>' >public/index.html
if [ "$HANG_AT" = hugo ]; then
    echo $$ >"$READY"
    exec sleep 60
fi
""",
    "uv": "#!/bin/sh\nexit 0\n",
    "rsync": """#!/bin/sh
for dest; do :; done
mkdir -p "$dest"
echo '<html></html>' >"$dest/partial.html"
if [ "$HANG_AT" = rsync ]; then
    echo $$ >"$READY"
    exec sleep 60
fi
[ "$FAIL_AT" != rsync ] || exit 23
""",
}

GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


@unittest.skipIf(
    sys.platform == "win32", "Windows cannot send SIGINT or SIGTERM to a child"
)
@unittest.skipUnless(shutil.which("bash") and shutil.which("git"), "needs bash and git")
class MakeReleaseInterruptTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = pathlib.Path(scratch.name)
        self.tree = base / "tree"
        self.root = base / "root"
        self.ready = base / "ready"
        self.log = base / "stderr"
        home = base / "home"
        stubs = base / "stubs"
        for directory in (self.tree, self.root, home, stubs):
            directory.mkdir()

        for name, body in STUBS.items():
            stub = stubs / name
            stub.write_text(body)
            stub.chmod(0o755)

        for path in COPIED:
            target = self.tree / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / path, target)
        static = self.tree / "static" / "page.txt"
        static.parent.mkdir()
        static.write_text("static\n")
        # The mtime assertion fails on a file newer than the commit, so this one is dated a day back.
        day_ago = time.time() - 86400
        os.utime(static, (day_ago, day_ago))

        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("DEPLOY_", "SITE_", "HUGO_", "GIT_"))
            and key not in ("ENV_FILE", "NO_LINK_DEST", "REQUIRE_BROTLI")
        }
        self.env.update(GIT_ENV)
        for command in (
            ["init", "-q"],
            ["add", "."],
            ["commit", "-q", "-m", "fixture"],
        ):
            subprocess.run(
                ["git", *command], cwd=self.tree, env=self.env, check=True, timeout=30
            )

        previous = self.root / PREVIOUS / "site"
        previous.mkdir(parents=True)
        (previous / "index.html").write_text("<html></html>\n")
        (self.root / "current").symlink_to(PREVIOUS)

        env_file = base / "staging.env"
        env_file.write_text(
            f"DEPLOY_ROOT={self.root}\nSITE_BASE_URL=https://example.invalid/\n"
        )
        env_file.chmod(0o600)

        self.env.update(
            ENV_FILE=str(env_file),
            HOME=str(home),
            MTIME_RESTORED="1",
            PATH=f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
            READY=str(self.ready),
        )

    def interrupt(self, hang_at: str, sent: signal.Signals) -> str:
        """Run the script until the stub at hang_at blocks, send it the signal, and return its stderr."""
        self.env["HANG_AT"] = hang_at
        with self.log.open("wb") as stderr:
            process = subprocess.Popen(
                ["bash", str(self.tree / "deploy/make-release.sh"), "", "interrupted"],
                cwd=self.tree,
                env=self.env,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
                start_new_session=True,
            )
        self.addCleanup(self.stop_group, process)

        deadline = time.monotonic() + 60
        while not self.ready.exists() or not self.ready.read_text().strip():
            if process.poll() is not None or time.monotonic() > deadline:
                self.fail(f"the run never reached {hang_at}: {self.log.read_text()}")
            time.sleep(0.05)
        stub_pid = int(self.ready.read_text())

        sent_at = time.monotonic()
        process.send_signal(sent)
        returncode = process.wait(timeout=30)
        elapsed = time.monotonic() - sent_at
        output = self.log.read_text()

        self.assertEqual(returncode, -sent, output)
        self.assertIn(f"interrupted by {sent.name}", output)
        # The script falls back to SIGKILL only after a 10 second bound, so a stop well inside it shows SIGTERM did the work.
        self.assertLess(elapsed, 5, "the children were not stopped by SIGTERM")
        with self.assertRaises(
            ProcessLookupError, msg="the blocked stub outlived the script"
        ):
            os.kill(stub_pid, 0)
        with self.assertRaises(
            ProcessLookupError, msg="a process in the run's group survived"
        ):
            os.killpg(process.pid, 0)
        return output

    def stop_group(self, process: subprocess.Popen[bytes]) -> None:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=30)

    def assert_root_unchanged(self) -> None:
        self.assertEqual(os.readlink(self.root / "current"), PREVIOUS)
        self.assertEqual(
            sorted(p.name for p in (self.root / "releases").iterdir()), ["previous"]
        )
        self.assertFalse((self.root / ".current.tmp").is_symlink())

    def test_sigterm_while_installing_removes_the_partial_release(self) -> None:
        self.interrupt("rsync", signal.SIGTERM)
        self.assert_root_unchanged()

    def test_sigint_while_installing_removes_the_partial_release(self) -> None:
        self.interrupt("rsync", signal.SIGINT)
        self.assert_root_unchanged()

    def test_failed_install_removes_the_partial_release(self) -> None:
        self.env.update(HANG_AT="", FAIL_AT="rsync")
        result = subprocess.run(
            ["bash", str(self.tree / "deploy/make-release.sh"), "", "failed"],
            cwd=self.tree,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assert_root_unchanged()

    def test_sigterm_while_building_stops_the_build(self) -> None:
        self.interrupt("hugo", signal.SIGTERM)
        self.assert_root_unchanged()


if __name__ == "__main__":
    unittest.main()
