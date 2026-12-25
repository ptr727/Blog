#!/usr/bin/env python3
"""Generate the Caddy redirect maps from the WordPress export.

Reads the export and the capture inventory, which live outside this repo, and writes the
committed maps under deploy/maps/. See capture/README.md for when to run it.

The capture directory comes from CAPTURE_ROOT, and a first argument wins over it. It
generates rather than gates, so it sits in scripts/ with the other tools run on demand.
"""

import argparse
import contextlib
import os
import pathlib
import re
import signal
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from types import FrameType

NS = {"wp": "http://wordpress.org/export/1.2/"}

# Anchored on the repository rather than on this file's own directory, because the two lists below live in checks/ and the maps in deploy/maps/, and neither follows this script if it moves again.
REPO = pathlib.Path(__file__).resolve().parent.parent
CHECKS = REPO / "checks"

# Blogger truncates an auto-generated slug at this many characters, on a whole-word boundary.
# For a longer slug the truncated form is the URL Blogger served, and so the one in search indexes.
# The WordPress importer registers the full slug, and both answer, so both are mapped.
BLOGGER_SLUG_LIMIT = 39

# Blogger addresses matching neither slug form, each one Blogger served or the contract lists.
# Each names the Blogger address it stands for, so its destination stays derived from the export.
BLOGGER_ALIASES = {
    "/2008/05/how-difficult-can-it-be-to-transfer.html": "/2008/05/81.html",
    "/2011/07/synology-ds1511-vs-qnap-ts-859-pro-iscsi.html": "/2011/07/synology-ds1511-vs-qnap-ts-859-pro-iscsi-mpio-performance.html",
    "/2011/07/synology-ds2411-performance.html": "/2011/07/synology-ds2411-performance-review.html",
}

# One-segment URLs whose destination the export cannot supply, which the resolver below would send to the home page.
# /robots.txt/ names a file served at the root, and /viljoen-family/ moved to its own site, so its shortlink goes there as well.
# Named here rather than hand-edited into the generated map, because the map is rewritten from the capture and a hand edit does not survive.
# /osd.xml/ stays out deliberately.
# It was the old platform's OpenSearch description and this site emits no such file, so the home page remains the honest destination for it.
FIXED_DESTINATIONS = {
    "/robots.txt/": "/robots.txt",
    "/viljoen-family/": "https://viljoen.family/",
}


def text(el: ET.Element, path: str) -> str:
    node = el.find(path, NS)
    return node.text if node is not None and node.text else ""


def path_of(url: str) -> str:
    """Strip the scheme and host, leaving a rooted path with a trailing slash."""
    return re.sub(r"^https?://[^/]+", "", url).rstrip("/") + "/"


def blogger_truncate(slug: str, limit: int = BLOGGER_SLUG_LIMIT) -> str:
    """Join the slug's words while the result stays within `limit` characters."""
    out = ""
    for word in slug.split("-"):
        candidate = word if not out else f"{out}-{word}"
        if len(candidate) > limit:
            break
        out = candidate
    return out


def write_map(path: pathlib.Path, pairs: list[tuple[str, str]]) -> int:
    """Write through a scratch file, so the map holds either its old rows or the new ones."""
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f".build-redirects-{path.name}")
    try:
        scratch.write_text("".join(f"{k} {v}\n" for k, v in pairs), encoding="utf-8")
        os.replace(scratch, path)
    finally:
        scratch.unlink(missing_ok=True)
    return len(pairs)


def main(argv: list[str] | None = None) -> int:
    # CAPTURE_ROOT is the default and an argument wins over it, the same shape DEPLOY_ROOT uses.
    # Unset and unsupplied is refused rather than guessed: a wrong-but-plausible capture yields maps that are empty and indistinguishable from working ones.
    # --print-export names the selected export and writes nothing.
    # The run-wp2hugo.sh script calls it rather than reimplementing the choice, so the conversion and the maps are provably built from the same file.
    # A shell reimplementation cannot match this anyway: the test is that ONE item carries both post_type=post and status=publish, and two greps over a whole file would accept a media-only export that happens to contain both words.
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument(
        "--print-export",
        action="store_true",
        help="name the selected export and write nothing",
    )
    parser.add_argument(
        "capture", nargs="?", help="the capture directory, else CAPTURE_ROOT"
    )
    args = parser.parse_args(argv)
    print_export: bool = args.print_export
    given: str | None = args.capture
    chosen = given or os.environ.get("CAPTURE_ROOT", "")
    if not chosen:
        parser.print_usage(sys.stderr)
        print(
            "CAPTURE_ROOT is not set and no capture directory was given",
            file=sys.stderr,
        )
        print("see .secrets/example.env and ENVIRONMENT.md", file=sys.stderr)
        return 2
    capture = pathlib.Path(chosen)
    out = REPO / "deploy" / "maps"

    # An account holds several exports, and a media-only one carries the attachments but no posts.
    # Filesystem order decides which a glob returns, and the wrong one yields empty maps that look valid.
    # Selection is by content, and an ambiguous result aborts rather than guesses.
    candidates = sorted(capture.glob("export/raw/**/*.xml"))
    if not candidates:
        print(
            f"no WordPress export XML found under {capture}/export/raw", file=sys.stderr
        )
        return 1
    with_posts: list[tuple[pathlib.Path, ET.Element]] = []
    for path in candidates:
        tree = ET.parse(path).getroot()
        if any(
            text(i, "wp:post_type") == "post" and text(i, "wp:status") == "publish"
            for i in tree.iter("item")
        ):
            with_posts.append((path, tree))
    if len(with_posts) != 1:
        print(
            f"expected exactly 1 export containing published posts, found {len(with_posts)}:",
            file=sys.stderr,
        )
        for path, _ in with_posts:
            print(f"  {path}", file=sys.stderr)
        return 1
    src, root = with_posts[0]
    if print_export:
        print(src)
        return 0
    print(f"export: {src}")

    posts: dict[str, str] = {}
    attachments: list[tuple[str, str]] = []
    blogger: list[tuple[str, str, str, str]] = []
    terms: list[tuple[str, str]] = []
    for item in root.iter("item"):
        pid = text(item, "wp:post_id")
        ptype = text(item, "wp:post_type")
        published = text(item, "wp:status") == "publish"
        if ptype in ("post", "page") and published:
            link = path_of(text(item, "link"))
            posts[pid] = FIXED_DESTINATIONS.get(link, link)
            # Any blogger_* postmeta marks a post from before the move off Blogger.
            # The permalink value is a numeric post id rather than a path, which keys the post's comment feed.
            # The old path is rebuilt from the publish date and the slug.
            meta = {
                text(m, "wp:meta_key"): text(m, "wp:meta_value")
                for m in item.findall("wp:postmeta", NS)
            }
            if ptype == "post" and any(k.startswith("blogger_") for k in meta):
                blogger_id = next(
                    v
                    for k, v in meta.items()
                    if k.startswith("blogger_") and k.endswith("_permalink")
                )
                blogger.append(
                    (
                        text(item, "wp:post_date"),
                        text(item, "wp:post_name"),
                        blogger_id,
                        posts[pid],
                    )
                )
        elif ptype == "attachment":
            attachments.append(
                (text(item, "wp:post_name"), text(item, "wp:post_parent"))
            )

    for tag in root.iter("{http://wordpress.org/export/1.2/}tag"):
        terms.append((text(tag, "wp:tag_slug"), "tag"))
    for cat in root.iter("{http://wordpress.org/export/1.2/}category"):
        terms.append((text(cat, "wp:category_nicename"), "category"))

    # --- p-ids.map : /?p=<id> -> permalink
    n_pids = write_map(
        out / "p-ids.map", sorted(posts.items(), key=lambda kv: int(kv[0]))
    )

    # --- blogger.map : /YYYY/MM/<slug>.html and /feeds/<id>/comments/default -> permalink, both slug forms
    bmap: dict[str, str] = {}
    truncated = 0
    for date, name, blogger_id, dest in blogger:
        prefix = f"/{date[:4]}/{date[5:7]}"
        bmap[f"{prefix}/{name}.html"] = dest
        bmap[f"/feeds/{blogger_id}/comments/default"] = dest
        short = blogger_truncate(name)
        if short != name:
            bmap[f"{prefix}/{short}.html"] = dest
            truncated += 1
    for alias, canonical in BLOGGER_ALIASES.items():
        bmap[alias] = bmap[canonical]
    n_blogger = write_map(out / "blogger.map", sorted(bmap.items()))

    # Blogger label archives, keyed on the label rather than on a path.
    # Destinations come from the golden render list, not the export's term table, which disagrees with it.
    # A term the generator does not build is itself a redirect, so pointing a label at one chains them.
    # Reading the render list also resolves a slug that exists as both a tag and a category.
    # Map lookups are case-sensitive, so each slug is emitted alongside a capitalized variant.
    rendered: set[tuple[str, str]] = set()
    for line in (CHECKS / "golden-urls.txt").read_text(encoding="utf-8").splitlines():
        if m := re.match(r"^/(tag|category)/([^/]+)/$", line.strip()):
            rendered.add((m.group(2), m.group(1)))
    destinations: dict[str, str] = {}
    for slug, kind in sorted(set(terms)):
        if slug and (slug, kind) in rendered:
            destinations[slug] = f"/{kind}/{slug}/"
    labels: dict[str, str] = {}
    for slug, dest in destinations.items():
        labels[slug] = dest
        # Capitalizing a slug that starts with a digit changes nothing, yielding one entry instead of two.
        labels[slug.capitalize()] = dest
    n_labels = write_map(out / "labels.map", sorted(labels.items()))
    n_terms = len(destinations)

    # WordPress keeps a taxonomy term alive once created and answers an empty one with a 200 page.
    # Hugo builds a term page only where posts exist, so an empty term would become a hard 404.
    # Each redirects to the same-named category where one exists, otherwise to the archive index.
    empty_terms: dict[str, str] = {}
    for slug, kind in sorted(set(terms)):
        if slug and (slug, kind) not in rendered:
            counterpart = f"/category/{slug}/"
            target = counterpart if (slug, "category") in rendered else "/all/"
            empty_terms[f"/{kind}/{slug}/"] = target
    n_empty = write_map(out / "terms.map", sorted(empty_terms.items()))

    # Only the one-segment URLs no Caddyfile rule already covers.
    # An entry duplicating a rule is dead weight that also shadows it.
    covered = re.compile(
        r"^/\d{4}(/\d{2})?(/page/\d+)?/?$"  # date archives and their pagination
        r"|^/feed/?$"  # site feed
        r"|^/author/"  # author archive
        r"|^/\d{4}/\d{2}/\d{2}/"  # anything under a post date
        r"|^/(tag|category)/[^/]+/feed/?$"  # term feeds
        r"|^/p/[^/]+\.html$"  # Blogger static pages
        r"|^/[^.]*[^./]$"  # a map key without its slash, which @mapped_slash serves
    )
    # The repo's list, not the capture's, which is a frozen snapshot from before the contract grew.
    redirects = (CHECKS / "redirect-urls.txt").read_text(encoding="utf-8").splitlines()
    needed = [
        u
        for u in (line.strip() for line in redirects)
        if u and u.count("/") == 2 and not covered.match(u)
    ]

    # Attachments with a real post_parent resolve directly.
    by_slug = {s: posts[p] for s, p in attachments if s and p in posts}

    # An unattached attachment carries no parent, which is why it appears as a bare one-segment URL.
    # The export cannot resolve it, but the media inventory records which post embeds the file.
    # Recovering the parent that way lands a visitor on the post that showed the image.
    file_to_post: dict[str, str] = {}
    inv = capture / "inventory" / "media-urls.tsv"
    if inv.exists():
        for line in inv.read_text(encoding="utf-8").splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) >= 4:
                stem = pathlib.PurePosixPath(parts[1].split("?")[0]).stem.lower()
                stem = re.sub(r"-\d{2,4}x\d{2,4}$", "", stem)
                file_to_post.setdefault(stem, re.sub(r"^https?://[^/]+", "", parts[3]))

    resolved: list[tuple[str, str]] = []
    orphan: list[str] = []
    via_parent, via_media = 0, 0
    for u in needed:
        slug = u.strip("/")
        if u in FIXED_DESTINATIONS:
            resolved.append((u, FIXED_DESTINATIONS[u]))
        elif slug in by_slug:
            resolved.append((u, by_slug[slug]))
            via_parent += 1
        elif slug.lower() in file_to_post:
            resolved.append((u, file_to_post[slug.lower()]))
            via_media += 1
        else:
            resolved.append((u, "/"))
            orphan.append(u)
    n_slugs = write_map(out / "slugs.map", sorted(resolved))

    # A wrong export, a renamed key, or a missing inventory all produce a map that is empty or nearly so.
    # An empty map is indistinguishable from a working one until the redirects are live.
    # The floors sit under the known-good counts, so a re-export may move while a collapse may not.
    floors = {
        "p-ids.map": (n_pids, 105),
        "blogger.map": (n_blogger, 55),
        "labels.map": (n_labels, 380),
        "slugs.map": (n_slugs, 100),
    }
    failed = [
        f"{name}: {count} entries, expected at least {floor}"
        for name, (count, floor) in floors.items()
        if count < floor
    ]
    if failed:
        print("map generation collapsed:", file=sys.stderr)
        for line in failed:
            print(f"  {line}", file=sys.stderr)
        return 1

    print(f"p-ids.map   : {n_pids} entries  (/?p=<id> -> permalink)")
    print(
        f"blogger.map : {n_blogger} entries  ({truncated} posts also mapped under a truncated Blogger slug, {len(BLOGGER_ALIASES)} aliases, {len(blogger)} comment feeds)"
    )
    print(
        f"labels.map  : {n_labels} entries  ({n_terms} terms, each with a capitalized variant)"
    )
    print(
        f"terms.map   : {n_empty} entries  (term archives WordPress serves that Hugo will not build)"
    )
    print(f"slugs.map   : {n_slugs} entries")
    print(f"              {via_parent:3} via WXR post_parent")
    print(
        f"              {via_media:3} via the media inventory (unattached, file is embedded in a post)"
    )
    print(f"              {len(orphan):3} unresolvable -> /")
    if orphan:
        print("\n  unresolvable:")
        for u in orphan:
            print(f"    {u}")
    return 0


def install_handlers(received: list[int]) -> Callable[[int, FrameType | None], None]:
    """Route SIGINT and SIGTERM to one KeyboardInterrupt, recording the first."""

    def on_signal(signum: int, frame: FrameType | None) -> None:
        if received or (frame is not None and frame.f_code is on_signal.__code__):
            return
        received.append(signum)
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_signal)
    if signal.getsignal(signal.SIGINT) is signal.default_int_handler:
        signal.signal(signal.SIGINT, on_signal)
    return on_signal


def end_by(signum: int) -> None:
    """Name the signal and die by it, so a calling shell stops too."""
    with contextlib.suppress(OSError):
        sys.stdout.flush()
    with contextlib.suppress(OSError):
        print(f"Interrupted by {signal.Signals(signum).name}.", file=sys.stderr)
    with contextlib.suppress(OSError):
        sys.stderr.flush()
    if sys.platform == "win32":
        os._exit(130)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)
    os._exit(128 + signum)


def run() -> None:
    received: list[int] = []
    try:
        install_handlers(received)
        status = main()
    except KeyboardInterrupt:
        end_by(received[0] if received else signal.SIGINT)
    else:
        sys.exit(status)


if __name__ == "__main__":
    run()
