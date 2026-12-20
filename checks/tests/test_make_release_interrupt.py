"""Signal make-release.sh mid-run and assert it leaves the deploy root as it found it.

The script runs from a scratch copy of the files it sources, with its own git history, so the build
writes nothing into this checkout. Its deploy root, environment file, and home directory are
scratch too, so the run never reads a real deploy root or home. Stubs stand in for hugo, uv,
rsync, and rm, and the last two pass through to the real command outside the step under test.
HANG_AT names that step, where a stub records its process ID once and then blocks. So the signal
lands at a known step rather than wherever the timing puts it. A refused argument runs to its
exit against the same fixtures, so the test sees both its status and that it changed nothing.
"""

import contextlib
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

# Enough older releases that the run reaches its prune with something to remove.
OLDER = tuple(f"older{index:02d}" for index in range(10))

FIXTURES = {
    "deploy/Caddyfile": "# release @@RELEASE@@\n",
    "deploy/maps/example.map": "/old /new\n",
    "sites/viljoen.family/index.html": "<html></html>\n",
    "sites/viljoen.family/af/index.html": "<html></html>\n",
}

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
if [ "$HANG_AT" = rsync ] || [ "$FAIL_AT" = rsync ]; then
    for dest; do :; done
    mkdir -p "$dest"
    echo '<html></html>' >"$dest/partial.html"
    [ "$FAIL_AT" != rsync ] || exit "${FAIL_STATUS:-23}"
    [ "$IGNORE_TERM" != 1 ] || trap '' TERM
    echo $$ >"$READY"
    exec sleep 60
fi
exec "$REAL_RSYNC" "$@"
""",
    "rm": """#!/bin/sh
for last; do :; done
case "$last" in
*/.pruned) [ "$RM_REFUSES" != pruned ] || exit 1 ;;
esac
if [ "$HANG_AT" = prune ]; then
    case "$last" in
    */.pruned)
        if [ -d "$last" ] && [ ! -s "$READY" ]; then
            echo $$ >"$READY"
            exec sleep 60
        fi
        ;;
    esac
fi
exec "$REAL_RM" "$@"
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
        for path, body in FIXTURES.items():
            target = self.tree / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body)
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
        for age, name in enumerate(OLDER):
            older = self.root / "releases" / name
            (older / "site").mkdir(parents=True)
            dated = day_ago - (len(OLDER) - age) * 3600
            os.utime(older, (dated, dated))

        env_file = base / "staging.env"
        env_file.write_text(
            f"DEPLOY_ROOT={self.root}\nSITE_BASE_URL=https://example.invalid/\n"
        )
        env_file.chmod(0o600)

        self.env.update(
            ENV_FILE=str(env_file),
            HOME=str(home),
            MTIME_RESTORED="1",
            NO_LINK_DEST="1",
            PATH=f"{stubs}{os.pathsep}{os.environ.get('PATH', '')}",
            READY=str(self.ready),
            REAL_RM=self.real(stubs, "rm"),
            REAL_RSYNC=self.real(stubs, "rsync"),
        )

    def real(self, stubs: pathlib.Path, name: str) -> str:
        """The command a stub delegates to, found before the stubs join PATH so it never calls itself."""
        found = shutil.which(name)
        if found is None:
            return ""
        if not os.path.isabs(found) or os.path.samefile(found, stubs / name):
            self.fail(f"{name} resolves to {found}, not to a real command")
        return found

    def start(
        self, hang_at: str, version: str = "interrupted"
    ) -> tuple[subprocess.Popen[bytes], int]:
        """Run the script until the stub at hang_at blocks, and return the run with the stub's process ID."""
        self.env["HANG_AT"] = hang_at
        with self.log.open("wb") as stderr:
            process = subprocess.Popen(
                ["bash", str(self.tree / "deploy/make-release.sh"), "", version],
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
        return process, int(self.ready.read_text())

    def run_to_end(
        self, version: str, fail_at: str = ""
    ) -> subprocess.CompletedProcess[str]:
        return self.run_with(fail_at, "", version)

    def run_with(self, fail_at: str, *args: str) -> subprocess.CompletedProcess[str]:
        self.env.update(HANG_AT="", FAIL_AT=fail_at)
        return subprocess.run(
            ["bash", str(self.tree / "deploy/make-release.sh"), *args],
            cwd=self.tree,
            env=self.env,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )

    def interrupt(self, hang_at: str, sent: signal.Signals) -> str:
        """Run the script until the stub at hang_at blocks, send it the signal, and return its stderr."""
        process, stub_pid = self.start(hang_at)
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
        """Kill whatever is left in the run's group, since a stub the script failed to stop outlives it."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=30)

    def releases(self) -> list[str]:
        return sorted(path.name for path in (self.root / "releases").iterdir())

    def assert_root_unchanged(self, leftover: bool = False) -> None:
        """Assert releases/ and current as setUp left them, with a leftover under .pruned only where expected."""
        self.assertEqual(os.readlink(self.root / "current"), PREVIOUS)
        self.assertEqual(self.releases(), sorted([*OLDER, "previous"]))
        self.assertFalse((self.root / ".current.tmp").is_symlink())
        self.assertEqual((self.root / ".pruned").exists(), leftover)
        self.assertEqual(list(self.root.glob(".staging-*")), [])

    def write_env_file(self, body: str) -> None:
        env_file = pathlib.Path(self.env["ENV_FILE"])
        env_file.write_text(body)

    def assert_refused(self, *args: str) -> None:
        result = self.run_with("", *args)
        self.assertEqual(result.returncode, 64, result.stderr)
        self.assertRegex(result.stderr, r"(?m)^usage: ")
        self.assert_root_unchanged()
        self.assertFalse((self.tree / "public").exists(), "the build ran")

    def test_refused_argument_exits_64_and_changes_nothing(self) -> None:
        for args in (
            ("--bogus-flag",),
            ("", "refused", "extra"),
            ("", "bad/version"),
            ("", "a..b"),
        ):
            with self.subTest(args=args):
                self.assert_refused(*args)

    def test_missing_deploy_root_exits_64_and_changes_nothing(self) -> None:
        self.write_env_file("SITE_BASE_URL=https://example.invalid/\n")
        self.assert_refused()

    def test_remote_environment_without_a_root_exits_64(self) -> None:
        self.write_env_file(
            f"DEPLOY_ROOT={self.root}\nDEPLOY_SSH_HOST=remote.invalid\n"
            "SITE_BASE_URL=https://example.invalid/\n"
        )
        self.assert_refused()

    def test_failed_command_exiting_64_exits_1(self) -> None:
        self.env["FAIL_STATUS"] = "64"
        result = self.run_to_end("failed", fail_at="rsync")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assert_root_unchanged()

    def test_sigterm_while_installing_removes_the_partial_release(self) -> None:
        self.interrupt("rsync", signal.SIGTERM)
        self.assert_root_unchanged()

    def test_sigint_while_installing_removes_the_partial_release(self) -> None:
        if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
            self.skipTest(
                "SIGINT is ignored here, and bash cannot trap a signal ignored at its start"
            )
        self.interrupt("rsync", signal.SIGINT)
        self.assert_root_unchanged()

    def test_failed_install_removes_the_partial_release(self) -> None:
        # A killed run under the same version leaves this, so the retry discards two directories of one name.
        (self.root / ".staging-failed" / "site").mkdir(parents=True)
        result = self.run_to_end("failed", fail_at="rsync")
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assert_root_unchanged()

    def test_failed_removal_keeps_the_status_and_releases_unchanged(self) -> None:
        self.env["RM_REFUSES"] = "pruned"
        result = self.run_to_end("failed", fail_at="rsync")
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertIn("could not remove", result.stderr)
        self.assert_root_unchanged(leftover=True)

    def test_failed_removal_after_sigterm_still_dies_by_the_signal(self) -> None:
        self.env["RM_REFUSES"] = "pruned"
        output = self.interrupt("rsync", signal.SIGTERM)
        self.assertIn("could not remove", output)
        self.assert_root_unchanged(leftover=True)

    def test_second_sigterm_inside_the_bound_does_not_restart_it(self) -> None:
        # The stub ignores SIGTERM, so the trap waits out its 10 second bound and then sends SIGKILL.
        self.env["IGNORE_TERM"] = "1"
        process, stub_pid = self.start("rsync")
        sent_at = time.monotonic()
        process.send_signal(signal.SIGTERM)
        time.sleep(7)
        process.send_signal(signal.SIGTERM)
        returncode = process.wait(timeout=30)
        elapsed = time.monotonic() - sent_at
        output = self.log.read_text()

        self.assertEqual(returncode, -signal.SIGTERM, output)
        self.assertEqual(output.count("interrupted by SIGTERM"), 1, output)
        # A second signal that restarted the bound would hold the run until about 17 seconds.
        self.assertLess(elapsed, 14, "the second signal restarted the bound")
        with self.assertRaises(
            ProcessLookupError, msg="the stub ignoring SIGTERM outlived the script"
        ):
            os.kill(stub_pid, 0)
        self.assert_root_unchanged()

    def test_sigterm_while_building_stops_the_build(self) -> None:
        self.interrupt("hugo", signal.SIGTERM)
        self.assert_root_unchanged()

    def test_sigterm_while_pruning_keeps_the_new_release_live(self) -> None:
        if not self.env["REAL_RSYNC"]:
            self.skipTest("a run that reaches its prune needs rsync")
        self.interrupt("prune", signal.SIGTERM)
        self.assertEqual(os.readlink(self.root / "current"), "releases/interrupted")
        self.assertTrue((self.root / "current" / "site" / "index.html").is_file())
        self.assertFalse((self.root / ".current.tmp").is_symlink())
        self.assertFalse((self.root / ".pruned").exists())
        releases = self.releases()
        self.assertIn("interrupted", releases)
        self.assertLessEqual(len(releases), len(OLDER))
        for name in releases:
            self.assertTrue((self.root / "releases" / name / "site").is_dir(), name)

    def test_sigkill_leaves_releases_whole_and_the_next_run_clears_it(self) -> None:
        if not self.env["REAL_RSYNC"]:
            self.skipTest("a run that completes needs rsync")
        process, _ = self.start("rsync", "killed")
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=30)
        self.assertEqual(self.releases(), sorted([*OLDER, "previous"]))
        self.assertTrue((self.root / ".staging-killed").is_dir())

        result = self.run_to_end("second")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(os.readlink(self.root / "current"), "releases/second")
        self.assertEqual(list(self.root.glob(".staging-*")), [])
        self.assertFalse((self.root / ".pruned").exists())
        releases = self.releases()
        self.assertLessEqual(len(releases), len(OLDER))
        for name in releases:
            self.assertTrue((self.root / "releases" / name / "site").is_dir(), name)


if __name__ == "__main__":
    unittest.main()
