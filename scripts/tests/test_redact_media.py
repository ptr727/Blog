"""Tests for `scripts/redact_media.py`, on images built here rather than taken from the archive.

Run with `uv run --no-project --with-requirements scripts/requirements.txt python -m pytest scripts`.
"""

import contextlib
import hashlib
import io
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Mapping
from types import FrameType
from unittest import mock

import PIL
from PIL import Image

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent / "checks"))
import media_metadata_gate as gate
import media_redactions_gate as check

import redact_media as redact


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def jpeg(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), color).save(out, "JPEG", quality=90)
    return out.getvalue()


def png(**params: object) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 200, 60)).save(out, "PNG", **params)
    return out.getvalue()


class RedactMediaTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name)
        (self.repo / "checks").mkdir()
        (self.repo / "static").mkdir()
        self.manifest_path = self.repo / "checks" / "media-redactions.json"
        paths = mock.patch.multiple(redact, REPO=self.repo, MANIFEST=self.manifest_path)
        paths.start()
        self.addCleanup(paths.stop)
        self.git("init", "-q")

    def add(
        self, name: str, data: bytes, entry: Mapping[str, object] | None
    ) -> pathlib.Path:
        path = self.repo / "static" / name
        path.write_bytes(data)
        files: dict[str, object] = {}
        if self.manifest_path.exists():
            files.update(self.manifest()["files"])
        files[f"static/{name}"] = entry
        self.manifest_path.write_text(json.dumps({"files": files}, indent=2) + "\n")
        return path

    def git(self, *argv: str) -> None:
        subprocess.run(
            [
                "git",
                "-C",
                str(self.repo),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "-c",
                "commit.gpgsign=false",
                "-c",
                f"core.hooksPath={os.devnull}",
                *argv,
            ],
            check=True,
            capture_output=True,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )

    def commit(self) -> None:
        self.git("add", "checks", "static")
        self.git("commit", "-q", "-m", "round")

    def manifest(self) -> dict[str, dict[str, dict[str, object]]]:
        manifest: dict[str, dict[str, dict[str, object]]] = json.loads(
            self.manifest_path.read_text()
        )
        return manifest

    def run_script(self, *argv: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("sys.argv", ["redact", *argv]):
            code = redact.main()
        return code, out.getvalue()

    def test_record_then_rerun_converges(self) -> None:
        path = self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]], "crop": None})
        code, out = self.run_script("--record")
        self.assertEqual(code, 0, out)
        entry = self.manifest()["files"]["static/a.jpg"]
        self.assertEqual(sha256(path.read_bytes()), entry["result"])
        self.assertEqual(entry["declared"], check.declared(entry))
        code, out = self.run_script("--record")
        self.assertEqual(code, 0, out)
        self.assertIn("1 already redacted", out)

    def test_failed_redaction_records_nothing(self) -> None:
        original = jpeg()
        path = self.add("a.jpg", original, {"fill": [[8, 8, 900, 24]]})
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("outside", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(path.read_bytes(), original)

    def test_one_failure_leaves_every_entry_unwritten(self) -> None:
        original = jpeg()
        good = self.add("good.jpg", original, {"fill": [[8, 8, 24, 24]]})
        self.add("bad.jpg", jpeg((1, 2, 3)), {"fill": [[8.0, 8, 24, 24]]})
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("not four integers", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(good.read_bytes(), original)

    def test_unchanged_entry_is_compared_under_record(self) -> None:
        data = jpeg()
        entry = {"fill": [[8, 8, 24, 24]], "source": sha256(data), "result": "0" * 64}
        entry["declared"] = check.declared(entry)
        self.add("a.jpg", data, entry)
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("does not match its result hash", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)

    def test_deleted_digest_re_records_an_unchanged_entry(self) -> None:
        original = jpeg()
        path = self.add("a.jpg", original, {"fill": [[8, 8, 24, 24]]})
        self.assertEqual(self.run_script("--record")[0], 0)
        redacted = path.read_bytes()
        out = io.BytesIO()
        Image.open(io.BytesIO(redacted)).save(out, "JPEG", quality=50)
        older = out.getvalue()
        entry = self.manifest()["files"]["static/a.jpg"] | {"result": sha256(older)}
        self.add("a.jpg", older, entry)
        self.commit()
        self.add("a.jpg", original, entry)
        code, text = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("does not match its result hash", text)
        stale = {key: value for key, value in entry.items() if key != "declared"}
        self.add("a.jpg", original, stale)
        code, text = self.run_script("--record")
        self.assertEqual(code, 0, text)
        recorded = self.manifest()["files"]["static/a.jpg"]
        self.assertEqual(recorded["result"], sha256(redacted))
        self.assertEqual(sha256(path.read_bytes()), recorded["result"])
        self.assertEqual(recorded["declared"], check.declared(recorded))
        self.add("a.jpg", older, recorded | {"declared": None})
        code, text = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("already carries an earlier round's fills", text)

    def test_changed_entry_needs_a_normalized_source(self) -> None:
        self.add("a.png", png(pnginfo=text_chunk()), {"fill": [[8, 8, 24, 24]]})
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("not normalized", out)
        self.assertNotIn("result", self.manifest()["files"]["static/a.png"])

    def test_source_holding_earlier_fills_is_refused(self) -> None:
        original = jpeg()
        path = self.add("a.jpg", original, {"fill": [[8, 8, 24, 24]]})
        self.assertEqual(self.run_script("--record")[0], 0)
        self.commit()
        first_round = path.read_bytes()
        entry = self.manifest()["files"]["static/a.jpg"]
        self.add("a.jpg", original, entry | {"fill": [[32, 8, 48, 24]]})
        self.assertEqual(self.run_script("--record")[0], 0)
        self.commit()
        entry = self.manifest()["files"]["static/a.jpg"]
        self.add("a.jpg", first_round, entry | {"fill": [[8, 24, 24, 40]]})
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("already carries an earlier round's fills", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(path.read_bytes(), first_round)
        self.add("a.jpg", original, entry | {"fill": [[8, 24, 24, 40]]})
        code, out = self.run_script("--record")
        self.assertEqual(code, 0, out)

    def test_uncommitted_round_counts_as_history(self) -> None:
        path = self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]]})
        self.assertEqual(self.run_script("--record")[0], 0)
        redacted = path.read_bytes()
        copy = self.add("b.jpg", redacted, {"fill": [[32, 8, 48, 24]]})
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("static/b.jpg: already carries an earlier round's fills", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(copy.read_bytes(), redacted)

    def test_stale_digest_on_a_redacted_file_is_refused(self) -> None:
        path = self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]]})
        self.assertEqual(self.run_script("--record")[0], 0)
        redacted = path.read_bytes()
        entry = self.manifest()["files"]["static/a.jpg"]
        self.add("a.jpg", redacted, entry | {"declared": None})
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("restore its original first", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(path.read_bytes(), redacted)

    def test_re_record_needs_the_recorded_source(self) -> None:
        path = self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]]})
        self.assertEqual(self.run_script("--record")[0], 0)
        entry = self.manifest()["files"]["static/a.jpg"] | {"declared": None}
        other = jpeg((1, 2, 3))
        self.add("a.jpg", other, entry)
        before = self.manifest_path.read_bytes()
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("not the original its source hash records", out)
        self.assertEqual(self.manifest_path.read_bytes(), before)
        self.assertEqual(path.read_bytes(), other)
        del entry["source"]
        self.add("a.jpg", other, entry)
        code, out = self.run_script("--record")
        self.assertEqual(code, 0, out)
        recorded = self.manifest()["files"]["static/a.jpg"]
        self.assertEqual(recorded["source"], sha256(other))
        self.assertEqual(sha256(path.read_bytes()), recorded["result"])

    def test_unreadable_history_is_an_error(self) -> None:
        path = self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]]})
        before = path.read_bytes()
        with mock.patch.object(subprocess, "run", side_effect=FileNotFoundError("git")):
            code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("cannot read the manifest's history", out)
        self.assertEqual(path.read_bytes(), before)

    def test_malformed_boxes_are_errors_not_crashes(self) -> None:
        for box in ([8, 8, 24, True], [8, 8, 24], "8,8,24,24", None):
            with self.subTest(box=box):
                self.add("a.jpg", jpeg(), {"fill": [box]})
                code, out = self.run_script("--record")
                self.assertEqual(code, 1)
                self.assertIn("not four integers", out)
        self.add("a.jpg", jpeg(), {"fill": None})
        code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("not a list", out)

    def test_pillow_other_than_the_pin_is_refused(self) -> None:
        self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]], "crop": None})
        with mock.patch.object(PIL, "__version__", "0.0.0"):
            code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("not the version requirements.txt pins", out)

    def test_entry_that_is_not_an_object_is_an_error(self) -> None:
        self.add("a.jpg", jpeg(), None)
        code, out = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("not an object", out)

    def test_apply_writes_good_entries_beside_a_failure(self) -> None:
        data = jpeg()
        entry = {"fill": [[8, 8, 24, 24]]}
        self.add("good.jpg", data, entry)
        self.run_script("--record")
        recorded = self.manifest()["files"]["static/good.jpg"]
        good = self.add("good.jpg", data, recorded)
        self.add("bad.jpg", jpeg((1, 2, 3)), {"fill": [[8, 8, 900, 24]]})
        code, _ = self.run_script("--apply")
        self.assertEqual(code, 1)
        self.assertEqual(sha256(good.read_bytes()), recorded["result"])

    def test_failed_replace_does_not_stop_later_files(self) -> None:
        original = jpeg()
        for name in ("a.jpg", "b.jpg"):
            self.add(name, original, {"fill": [[8, 8, 24, 24]]})
        self.run_script("--record")
        entries = self.manifest()["files"]
        for name in ("a.jpg", "b.jpg"):
            self.add(name, original, entries[f"static/{name}"])
        first = self.repo / "static" / "a.jpg"
        real = redact.replace

        def fail_on_first(target: pathlib.Path, data: bytes) -> None:
            if target == first:
                raise PermissionError("in use")
            real(target, data)

        with mock.patch.object(redact, "replace", fail_on_first):
            code, _ = self.run_script("--apply")
        self.assertEqual(code, 1)
        second = (self.repo / "static" / "b.jpg").read_bytes()
        self.assertEqual(sha256(second), entries["static/b.jpg"]["result"])

    def test_failed_manifest_write_counts_held_files(self) -> None:
        original = jpeg()
        path = self.add("a.jpg", original, {"fill": [[8, 8, 24, 24]]})
        real = redact.replace

        def fail_on_manifest(target: pathlib.Path, data: bytes) -> None:
            if target == self.manifest_path:
                raise PermissionError("read-only")
            real(target, data)

        with mock.patch.object(redact, "replace", fail_on_manifest):
            code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertIn("1 not written", out)
        self.assertEqual(path.read_bytes(), original)

    def test_failed_replace_after_record_converges(self) -> None:
        original = jpeg()
        path = self.add("a.jpg", original, {"fill": [[8, 8, 24, 24]]})
        real = redact.replace

        def fail_on_media(target: pathlib.Path, data: bytes) -> None:
            if target == path:
                raise PermissionError("in use")
            real(target, data)

        with mock.patch.object(redact, "replace", fail_on_media):
            code, out = self.run_script("--record")
        self.assertEqual(code, 1)
        self.assertEqual(path.read_bytes(), original)
        code, out = self.run_script("--apply")
        self.assertEqual(code, 0, out)
        entry = self.manifest()["files"]["static/a.jpg"]
        self.assertEqual(sha256(path.read_bytes()), entry["result"])

    def test_missing_file_is_an_error(self) -> None:
        self.add("a.jpg", jpeg(), {"fill": [[8, 8, 24, 24]]}).unlink()
        code, out = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("static/a.jpg:", out)

    def test_animated_png_is_refused(self) -> None:
        frames = [
            Image.new("RGB", (32, 32), color) for color in ((255, 0, 0), (0, 0, 255))
        ]
        out = io.BytesIO()
        frames[0].save(out, "PNG", save_all=True, append_images=frames[1:])
        with self.assertRaisesRegex(ValueError, "animated"):
            redact.redact(out.getvalue(), {"fill": [[1, 1, 4, 4]]})

    def test_unwritable_subsampling_is_refused(self) -> None:
        data = bytearray(jpeg())
        sof = data.index(b"\xff\xc0")
        # Forge 4:4:0 by giving the luma component two vertical samples per block.
        data[sof + 11] = 0x12
        with self.assertRaisesRegex(ValueError, "subsampling"):
            redact.redact(bytes(data), {"fill": [[1, 1, 4, 4]]})


class PinnedOutputTests(unittest.TestCase):
    """The fixtures are fixed bytes, so a different result comes from Pillow or from the redaction code."""

    def test_fixtures_redact_to_their_committed_results(self) -> None:
        fixtures = SCRIPTS / "tests" / "redact-fixtures"
        files = json.loads((fixtures / "expected.json").read_text())["files"]
        images = {
            path.name
            for path in fixtures.iterdir()
            if path.suffix.lower() in (".jpg", ".jpeg", ".png")
            and not path.name.startswith(".")
        }
        self.assertTrue(files)
        self.assertEqual(set(files), images)
        for name, entry in files.items():
            with self.subTest(name=name):
                data = (fixtures / name).read_bytes()
                self.assertEqual(sha256(data), entry["source"], "fixture edited")
                self.assertFalse(gate.scan(data), "fixture not gate-clean")
                self.assertEqual(
                    sha256(redact.redact(data, entry)),
                    entry["result"],
                    f"{name} redacts to other bytes under Pillow {PIL.__version__}",
                )


def text_chunk() -> object:
    from PIL import PngImagePlugin

    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "constructed")
    return info


# Holds the first rename, the manifest's, so the scratch file exists while the test signals.
DRIVER = """
import os, pathlib, signal, sys, time
sys.path.insert(0, sys.argv[1])
import redact_media as redact
repo = pathlib.Path(sys.argv[2])
redact.REPO = repo
redact.MANIFEST = repo / "checks" / "media-redactions.json"
signal.signal(signal.SIGINT, signal.default_int_handler)
sys.argv = ["redact", "--record"]
ready = repo / "ready"

def hold(source, target):
    ready.write_text("ready")
    time.sleep(60)

os.replace = hold
redact.finish(*redact.run())
"""


class InterruptTests(unittest.TestCase):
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
            on_signal = redact.install_handlers(received)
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

    @unittest.skipIf(sys.platform == "win32", "no way to send SIGINT or SIGTERM")
    def test_signal_mid_write_dies_by_it_and_leaves_no_scratch(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name), tempfile.TemporaryDirectory() as tmp:
                repo = pathlib.Path(tmp)
                (repo / "checks").mkdir()
                (repo / "static").mkdir()
                data = jpeg()
                (repo / "static" / "a.jpg").write_bytes(data)
                manifest = {"files": {"static/a.jpg": {"fill": [[8, 8, 24, 24]]}}}
                manifest_path = repo / "checks" / "media-redactions.json"
                manifest_path.write_text(json.dumps(manifest))
                manifest_bytes = manifest_path.read_bytes()
                for argv in (
                    ["init", "-q"],
                    ["add", "checks", "static"],
                    ["commit", "-q", "-m", "round"],
                ):
                    subprocess.run(
                        [
                            "git",
                            "-C",
                            tmp,
                            "-c",
                            "user.name=Test",
                            "-c",
                            "user.email=test@example.com",
                            "-c",
                            "commit.gpgsign=false",
                            "-c",
                            f"core.hooksPath={os.devnull}",
                            *argv,
                        ],
                        check=True,
                        capture_output=True,
                        env={
                            k: v
                            for k, v in os.environ.items()
                            if not k.startswith("GIT_")
                        },
                    )
                proc = subprocess.Popen(
                    [sys.executable, "-c", DRIVER, str(SCRIPTS), str(repo)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                try:
                    ready = repo / "ready"
                    deadline = time.monotonic() + 30
                    while not ready.exists():
                        if proc.poll() is not None:
                            self.fail(f"exited early: {proc.communicate()}")
                        self.assertLess(
                            time.monotonic(), deadline, "never reached the write"
                        )
                        time.sleep(0.05)
                    self.assertEqual(len(list(repo.rglob(".redact-*"))), 1)
                    proc.send_signal(signum)
                    out, err = proc.communicate(timeout=30)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                self.assertEqual(proc.returncode, -signum, (out, err))
                self.assertIn(f"Interrupted by {signum.name}.", out.decode())
                self.assertNotIn(b"Traceback", err)
                self.assertEqual(list(repo.rglob(".redact-*")), [])
                self.assertEqual((repo / "static" / "a.jpg").read_bytes(), data)
                self.assertEqual(manifest_path.read_bytes(), manifest_bytes)


if __name__ == "__main__":
    unittest.main()
