"""Tests for `scripts/build_redirects.py`, on exports built here rather than taken from the capture."""

import contextlib
import io
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import build_redirects

SITE = "https://blog.example.com"


def item(pid: int, kind: str, name: str, **fields: str) -> str:
    link = fields.get("link", f"{SITE}/{name}/")
    meta = ""
    if "blogger_id" in fields:
        meta = (
            "<wp:postmeta><wp:meta_key>blogger_abc_permalink</wp:meta_key>"
            f"<wp:meta_value>{fields['blogger_id']}</wp:meta_value></wp:postmeta>"
        )
    return (
        f"<item><link>{link}</link><wp:post_id>{pid}</wp:post_id>"
        f"<wp:post_type>{kind}</wp:post_type>"
        f"<wp:status>{fields.get('status', 'publish')}</wp:status>"
        f"<wp:post_name>{name}</wp:post_name>"
        f"<wp:post_date>{fields.get('date', '2010-01-02 03:04:05')}</wp:post_date>"
        f"<wp:post_parent>{fields.get('parent', '0')}</wp:post_parent>{meta}</item>"
    )


def export(*parts: str) -> str:
    return (
        '<rss xmlns:wp="http://wordpress.org/export/1.2/"><channel>'
        + "".join(parts)
        + "</channel></rss>"
    )


def full_export() -> tuple[str, list[str], list[str]]:
    """An export large enough to clear every floor, with its render and redirect lists."""
    parts = [item(n, "post", f"post-{n}") for n in range(1, 111)]
    canonical = sorted(build_redirects.BLOGGER_ALIASES.values())
    names = [(path[1:5], path[6:8], path[9:-5]) for path in canonical]
    long_name = "a-very-long-constructed-title-that-blogger-would-have-cut"
    names.append(("2009", "03", long_name))
    names.extend(("2010", "01", f"old-{n}") for n in range(50))
    for offset, (year, month, name) in enumerate(names):
        parts.append(
            item(
                1000 + offset,
                "post",
                name,
                date=f"{year}-{month}-02 00:00:00",
                blogger_id=str(5000 + offset),
            )
        )
    parts.append(item(2000, "attachment", "attached-image", parent="1"))
    parts.append(item(2001, "post", "draft", status="draft"))

    rendered: list[str] = []
    for n in range(200):
        parts.append(f"<wp:tag><wp:tag_slug>term-{n}</wp:tag_slug></wp:tag>")
        rendered.append(f"/tag/term-{n}/")
    parts.append(
        "<wp:category><wp:category_nicename>shared</wp:category_nicename></wp:category>"
    )
    parts.append("<wp:tag><wp:tag_slug>shared</wp:tag_slug></wp:tag>")
    parts.append("<wp:tag><wp:tag_slug>unused</wp:tag_slug></wp:tag>")
    rendered.append("/category/shared/")

    redirects = ["/attached-image/", "/inventoried-image/", "/robots.txt/", "/feed/"]
    redirects.extend(f"/orphan-{n}/" for n in range(100))
    return export(*parts), rendered, redirects


class Tree(unittest.TestCase):
    """A scratch repository and capture that the module is pointed at."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = pathlib.Path(scratch.name)
        self.repo, self.capture = base / "repo", base / "capture"
        self.maps = self.repo / "deploy" / "maps"
        (self.repo / "checks").mkdir(parents=True)
        (self.capture / "export" / "raw").mkdir(parents=True)
        (self.capture / "inventory").mkdir()
        for name, value in (("REPO", self.repo), ("CHECKS", self.repo / "checks")):
            patcher = mock.patch.object(build_redirects, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_export(self, name: str, text: str) -> pathlib.Path:
        path = self.capture / "export" / "raw" / name
        path.write_text(text, encoding="utf-8")
        return path

    def run_main(self, *args: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = build_redirects.main([*args, str(self.capture)])
        return status, out.getvalue(), err.getvalue()

    def read_map(self, name: str) -> dict[str, str]:
        lines = (self.maps / name).read_text(encoding="utf-8").splitlines()
        rows = [line.split(" ") for line in lines]
        return {key: value for key, value in rows}


class MapTests(Tree):
    def test_maps_from_a_full_export(self) -> None:
        text, rendered, redirects = full_export()
        self.write_export("content.xml", text)
        checks = self.repo / "checks"
        (checks / "golden-urls.txt").write_text("\n".join(rendered), encoding="utf-8")
        (checks / "redirect-urls.txt").write_text(
            "\n".join(redirects), encoding="utf-8"
        )
        (self.capture / "inventory" / "media-urls.tsv").write_text(
            "kind\turl\tsize\tpost\n"
            f"img\t{SITE}/inventoried-image-300x200.jpg?w=1\t1\t{SITE}/post-2/\n",
            encoding="utf-8",
        )

        status, _, err = self.run_main()
        self.assertEqual(status, 0, err)

        ids = self.read_map("p-ids.map")
        self.assertEqual(ids["1"], "/post-1/")
        self.assertNotIn("2001", ids)
        self.assertEqual(list(ids)[:3], ["1", "2", "3"])

        blogger = self.read_map("blogger.map")
        long_name = "a-very-long-constructed-title-that-blogger-would-have-cut"
        full = f"/2009/03/{long_name}.html"
        short = f"/2009/03/{build_redirects.blogger_truncate(long_name)}.html"
        self.assertNotEqual(full, short)
        self.assertEqual(blogger[short], blogger[full])
        self.assertEqual(blogger["/feeds/5003/comments/default"], blogger[full])
        for alias, canonical in build_redirects.BLOGGER_ALIASES.items():
            self.assertEqual(blogger[alias], blogger[canonical])

        labels = self.read_map("labels.map")
        self.assertEqual(labels["term-1"], "/tag/term-1/")
        self.assertEqual(labels["Term-1"], "/tag/term-1/")
        self.assertEqual(labels["shared"], "/category/shared/")

        terms = self.read_map("terms.map")
        self.assertEqual(
            terms, {"/tag/shared/": "/category/shared/", "/tag/unused/": "/all/"}
        )

        slugs = self.read_map("slugs.map")
        self.assertEqual(slugs["/attached-image/"], "/post-1/")
        self.assertEqual(slugs["/inventoried-image/"], "/post-2/")
        self.assertEqual(slugs["/robots.txt/"], "/robots.txt")
        self.assertEqual(slugs["/orphan-0/"], "/")
        self.assertNotIn("/feed/", slugs)
        self.assertEqual(list(self.maps.glob(".build-redirects-*")), [])

    def test_collapsed_maps_fail(self) -> None:
        post = item(1, "post", "post-1")
        canonical = [
            item(
                2 + n,
                "post",
                path[9:-5],
                date=f"{path[1:5]}-{path[6:8]}-02 00:00:00",
                blogger_id=str(n),
            )
            for n, path in enumerate(build_redirects.BLOGGER_ALIASES.values())
        ]
        self.write_export("content.xml", export(post, *canonical))
        (self.repo / "checks" / "golden-urls.txt").write_text("")
        (self.repo / "checks" / "redirect-urls.txt").write_text("")
        status, _, err = self.run_main()
        self.assertEqual(status, 1)
        self.assertIn("map generation collapsed", err)


class SelectionTests(Tree):
    def test_print_export_names_the_one_with_published_posts(self) -> None:
        self.write_export("a-media.xml", export(item(1, "attachment", "image")))
        chosen = self.write_export("b-content.xml", export(item(2, "post", "post-2")))
        status, out, _ = self.run_main("--print-export")
        self.assertEqual((status, out), (0, f"{chosen}\n"))
        self.assertFalse(self.maps.exists())

    def test_ambiguous_or_missing_export_is_refused(self) -> None:
        status, _, err = self.run_main("--print-export")
        self.assertEqual(status, 1)
        self.assertIn("no WordPress export XML", err)
        self.write_export("a.xml", export(item(1, "post", "post-1")))
        self.write_export("b.xml", export(item(2, "post", "post-2")))
        status, _, err = self.run_main("--print-export")
        self.assertEqual(status, 1)
        self.assertIn("found 2", err)

    def test_unset_capture_is_refused(self) -> None:
        with (
            mock.patch.dict("os.environ", {"CAPTURE_ROOT": ""}),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(build_redirects.main([]), 2)


DRIVER = """
import os, pathlib, signal, sys, time
sys.path.insert(0, sys.argv[1])
import build_redirects as build
repo = pathlib.Path(sys.argv[2])
signal.signal(signal.SIGINT, signal.default_int_handler)

def hold(source, target):
    (repo / "ready").write_text("ready")
    time.sleep(60)

os.replace = hold
def main():
    return build.write_map(repo / "maps" / "a.map", [("new", "/")])

build.interrupt.finish(*build.interrupt.run(main))
"""


@unittest.skipIf(sys.platform == "win32", "no way to send SIGINT or SIGTERM")
class InterruptTests(unittest.TestCase):
    def test_signal_mid_write_dies_by_it_and_leaves_the_old_map(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name), tempfile.TemporaryDirectory() as tmp:
                repo = pathlib.Path(tmp)
                maps = repo / "maps"
                maps.mkdir()
                (maps / "a.map").write_text("old /\n")
                proc = subprocess.Popen(
                    [sys.executable, "-c", DRIVER, str(SCRIPTS), str(repo)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                try:
                    deadline = time.monotonic() + 30
                    while not (repo / "ready").exists():
                        if proc.poll() is not None:
                            self.fail(f"exited early: {proc.communicate()}")
                        self.assertLess(
                            time.monotonic(), deadline, "never reached the write"
                        )
                        time.sleep(0.05)
                    self.assertEqual(len(list(maps.glob(".build-redirects-*"))), 1)
                    proc.send_signal(signum)
                    out, err = proc.communicate(timeout=30)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                self.assertEqual(proc.returncode, -signum, (out, err))
                self.assertIn(f"Interrupted by {signum.name}.", err.decode())
                self.assertEqual(out, b"")
                self.assertNotIn(b"Traceback", err)
                self.assertEqual([p.name for p in maps.iterdir()], ["a.map"])
                self.assertEqual((maps / "a.map").read_text(), "old /\n")


if __name__ == "__main__":
    unittest.main()
