#!/usr/bin/env python3
"""Apply the redactions declared in `checks/media-redactions.json` to carried media.

Run on demand with
`uv run --no-project --with-requirements scripts/requirements.txt scripts/redact_media.py`,
rather than in CI, because it rewrites files.
`checks/media_redactions_gate.py` is the gate that proves the result.

**The manifest is the whole of the decision.** Each entry names a file, the flat
opaque fills and the crop it takes, and why, so a redaction is reviewed as data and
reproduced by running this rather than placed by hand. Nothing here looks for anything.

**Deterministic and idempotent.** An entry records the hash of the file it expects,
the normalized original, and the hash of the file it produces. A file already at its
result is left alone, a file at its source is redacted and must land on its result,
and a file at neither is an error rather than a guess. An entry also records a digest
of its fills and crop, so an edit to them that was never rerun fails the gate. The
Pillow version pinned in `scripts/requirements.txt`, with the codecs its wheel bundles
for the platform, is what makes the output reproducible byte for byte.

**A redacted file no longer holds its source, so changing one starts from history.**
Restore the file's original with `git checkout <revision> -- <file>`, normalize it
with `scripts/normalize_media.py --apply`, edit its entry, and run with `--record`.
A restored file whose hash any committed revision of the manifest records as a result
is refused, since it already carries an earlier round's fills.
A restored file other than the one the entry's `source` hash records is refused too.
Delete the entry's `source` hash as well to take a deliberately different original.
Dependabot moves the pin in `scripts/requirements.txt`. The unit tests redact fixed
synthetic images against committed result hashes, so a bump that moves their output fails.
A file already at its result is left alone, so a bump changes no committed file.
Accepting a bump that moves the output means updating the fixtures' hashes.
Each entry is then re-recorded when it is next run from its original.
Delete the entry's `declared` digest and run with `--record`, which takes the restored
original as its source again.
A Pillow other than the pinned one is refused.

A JPEG is written with its own quantization tables and chroma subsampling, which keeps
the generation loss outside a fill to a level or two, and a crop off the block grid
costs more. Its color profile is carried across and its Exif is not, since an Exif
block can hold a thumbnail of the frame before the fill. A PNG is written at 8 bits and
keeps its gamma, chromaticity, and sRGB chunks and its alpha channel, the fills opaque.
One whose transparency is a tRNS color key is refused, since the key carries across and
a fill in the key's color would come out transparent. An animated PNG is refused, since
a fill would reach only its first frame.
The output then goes through the same lossless drop as `scripts/normalize_media.py`.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import pathlib
import signal
import struct
import subprocess
import sys
from collections.abc import Callable, Mapping
from types import FrameType

# The one invocation that installs the pinned Pillow, named by both refusals below.
RUN = "uv run --no-project --with-requirements scripts/requirements.txt scripts/redact_media.py"


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply", action="store_true", help="write the files, rather than reporting"
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="for each entry whose declared digest is missing or stale, take the file, which must be the original its source hash records where the entry has one, as the source and record the result",
    )
    return parser


try:
    import PIL
    from PIL import Image, ImageDraw, JpegImagePlugin
except ModuleNotFoundError as error:
    # Run directly without Pillow, --help still answers and anything else is told how to run this.
    if __name__ != "__main__":
        raise
    arguments().parse_args()
    sys.exit(f"{error.name} is not installed, so run this with: {RUN}")

REPO = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = REPO / "checks" / "media-redactions.json"
REQUIREMENTS = pathlib.Path(__file__).resolve().with_name("requirements.txt")
FILL = (0, 0, 0)
# Named, so the formatter keeps an except form an older python3 still parses on a direct run.
MANIFEST_ERRORS = (ValueError, KeyError, TypeError, AttributeError)
PNG_COLOR_CHUNKS = (b"gAMA", b"cHRM", b"sRGB")

sys.path.insert(0, str(REPO / "checks"))
import media_metadata_gate as gate
import media_redactions_gate as check

import normalize_media as normalize


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    """Each chunk's type and its whole bytes, length and CRC included."""
    chunks, i = [], 8
    while i + 8 <= len(data):
        length = struct.unpack_from(">I", data, i)[0]
        chunks.append((data[i + 4 : i + 8], data[i : i + 12 + length]))
        i += 12 + length
    return chunks


def carry_png_color(source: bytes, result: bytes) -> bytes:
    """Put the source's color chunks back after IHDR, which Pillow does not write."""
    have = {kind for kind, _ in png_chunks(result)}
    extra = b"".join(
        raw
        for kind, raw in png_chunks(source)
        if kind in PNG_COLOR_CHUNKS and kind not in have
    )
    ihdr_end = 8 + 12 + struct.unpack_from(">I", result, 8)[0]
    return result[:ihdr_end] + extra + result[ihdr_end:]


def boxes(entry: Mapping[str, object]) -> tuple[list[list[int]], list[int] | None]:
    """The entry's fills and its crop, each checked to be four integers."""
    fill, crop = entry.get("fill", []), entry.get("crop")
    if not isinstance(fill, list):
        raise TypeError(f"fill {fill!r} is not a list of boxes")
    out = fill + ([crop] if crop is not None else [])
    for box in out:
        if not (
            isinstance(box, list)
            and len(box) == 4
            and all(type(value) is int for value in box)
        ):
            raise ValueError(f"box {box!r} is not four integers")
    return out[: len(fill)], out[-1] if crop is not None else None


def redact(data: bytes, entry: Mapping[str, object]) -> bytes:
    """Return the file's bytes with the entry's fills and crop applied."""
    source = Image.open(io.BytesIO(data))
    if source.format not in ("JPEG", "PNG") or source.mode not in ("RGB", "RGBA"):
        raise ValueError(f"unsupported {source.format} {source.mode}")
    if source.getexif().get(0x0112, 1) != 1:
        raise ValueError("rotated by Exif, so the manifest's coordinates are ambiguous")
    if "transparency" in source.info:
        raise ValueError("carries a tRNS color key, which a fill could match")
    if getattr(source, "n_frames", 1) != 1:
        raise ValueError("animated, and a fill would reach only its first frame")
    sampling = JpegImagePlugin.get_sampling(source) if source.format == "JPEG" else 0
    if sampling == -1:
        raise ValueError("chroma subsampling the JPEG writer cannot reproduce")
    width, height = source.size
    fills, crop = boxes(entry)
    for x0, y0, x1, y1 in fills + ([crop] if crop is not None else []):
        if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
            raise ValueError(f"box {[x0, y0, x1, y1]} is outside {width}x{height}")
    image = source.copy()
    draw = ImageDraw.Draw(image)
    for x0, y0, x1, y1 in fills:
        fill = FILL + (255,) if image.mode == "RGBA" else FILL
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=fill)
    if crop is not None:
        left, top, right, bottom = crop
        image = image.crop((left, top, right, bottom))

    out = io.BytesIO()
    options = {}
    if source.info.get("icc_profile"):
        options["icc_profile"] = source.info["icc_profile"]
    if source.format == "JPEG" and isinstance(source, JpegImagePlugin.JpegImageFile):
        image.save(
            out,
            "JPEG",
            qtables=source.quantization,
            subsampling=sampling,
            progressive=bool(source.info.get("progressive")),
            **options,
        )
    else:
        if source.info.get("dpi"):
            options["dpi"] = source.info["dpi"]
        image.save(out, "PNG", compress_level=9, **options)
    result = out.getvalue()
    if source.format == "PNG":
        result = carry_png_color(data, result)
    return normalize.normalize_bytes(result) or result


def replace(path: pathlib.Path, data: bytes) -> None:
    """Write through a scratch file, so the path holds either its old bytes or the new ones."""
    scratch = path.with_name(f".redact-{path.name}")
    try:
        scratch.write_bytes(data)
        os.replace(scratch, path)
    finally:
        scratch.unlink(missing_ok=True)


def results_in(text: bytes | str) -> set[str]:
    """The result hashes one revision of the manifest records, none if it does not parse."""
    try:
        entries = json.loads(text)["files"].values()
    except MANIFEST_ERRORS:
        return set()
    return {
        entry["result"]
        for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get("result"), str)
    }


def git(*argv: str) -> bytes:
    """Run git on this checkout, whatever repository a calling hook's environment names."""
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("GIT_")
    }
    return subprocess.run(
        ["git", "-C", str(REPO), *argv], capture_output=True, check=True, env=env
    ).stdout


def recorded_results() -> set[str]:
    """Every result hash the manifest records on disk or in a committed revision on any branch."""
    manifest = MANIFEST.relative_to(REPO).as_posix()
    revisions = git(
        "log",
        "--all",
        "--no-show-signature",
        "--format=%H",
        "--diff-filter=AM",
        "--",
        manifest,
    ).split()
    results = results_in(MANIFEST.read_bytes())
    for revision in revisions:
        results |= results_in(git("show", f"{revision.decode()}:{manifest}"))
    return results


def main() -> int:
    args = arguments().parse_args()
    apply = args.apply or args.record

    # The output is reproducible only under the pinned Pillow, which running this file directly does not install.
    pins = {line.strip().lower() for line in REQUIREMENTS.read_text().splitlines()}
    if f"pillow=={PIL.__version__}" not in pins:
        print(f"Pillow {PIL.__version__} is not the version {REQUIREMENTS.name} pins.")
        print(f"Run with `{RUN}`.")
        return 1

    manifest = json.loads(MANIFEST.read_text())
    done, errors = 0, []
    history: set[str] = set()
    history_read = False
    writes: list[tuple[pathlib.Path, str, bytes]] = []
    for name, entry in manifest["files"].items():
        path = REPO / name
        if not isinstance(entry, dict):
            errors.append(f"{name}: entry is not an object")
            continue
        try:
            data = path.read_bytes()
        except OSError as error:
            errors.append(f"{name}: {error.strerror or error}")
            continue
        current = sha256(data)
        spec = check.declared(entry)
        changed = spec != entry.get("declared")
        if changed and current == entry.get("result"):
            errors.append(
                f"{name}: declared digest missing or stale, restore its original first"
            )
            continue
        if changed and not args.record:
            errors.append(
                f"{name}: declared digest missing or stale, rerun with --record"
            )
            continue
        if current == entry.get("result"):
            done += 1
            continue
        if changed and not history_read:
            try:
                history, history_read = recorded_results(), True
            except (OSError, subprocess.CalledProcessError) as error:
                stderr = getattr(error, "stderr", None) or b""
                reason = stderr.decode(errors="replace").strip() or error
                errors.append(f"{name}: cannot read the manifest's history ({reason})")
                continue
        if changed and current in history:
            errors.append(
                f"{name}: already carries an earlier round's fills, restore the original from before them"
            )
            continue
        if changed and (unclean := gate.scan(data)):
            errors.append(
                f"{name}: not normalized ({', '.join(sorted(unclean))}), run scripts/normalize_media.py --apply"
            )
            continue
        if changed and entry.get("source") not in (None, current):
            errors.append(
                f"{name}: not the original its source hash records, restore that one, or delete the entry's source hash to take this file instead"
            )
            continue
        if not changed and current != entry.get("source"):
            errors.append(f"{name}: matches neither its source nor its result hash")
            continue
        try:
            new = redact(data, entry)
        except (OSError, TypeError, ValueError) as error:
            errors.append(f"{name}: {error}")
            continue
        if changed:
            entry["source"], entry["declared"] = current, spec
            entry["result"] = sha256(new)
        elif sha256(new) != entry.get("result"):
            errors.append(
                f"{name}: redacted output does not match its result hash (after a Pillow bump, delete its declared digest and rerun with --record)"
            )
            continue
        writes.append((path, current, new))
        print(f"{name}: to redact")

    moved = set()
    for path, current, _ in writes if apply else []:
        try:
            same = sha256(path.read_bytes()) == current
        except OSError:
            same = False
        if not same:
            moved.add(path)
            errors.append(
                f"{path.relative_to(REPO).as_posix()}: changed during the run"
            )
    # Under --record an entry that fails before writing starts writes neither the manifest nor any file.
    written = 0
    if apply and not (args.record and errors):
        # The manifest goes first, and each file is replaced whole, so an interrupted run leaves a file at its source.
        try:
            if args.record:
                replace(MANIFEST, (json.dumps(manifest, indent=2) + "\n").encode())
        except OSError as error:
            errors.append(f"{MANIFEST.name}: not written ({error})")
            moved.update(path for path, _, _ in writes)
        for path, _, new in writes:
            if path in moved:
                continue
            try:
                replace(path, new)
            except OSError as error:
                name = path.relative_to(REPO).as_posix()
                errors.append(f"{name}: not replaced, rerun to converge ({error})")
                continue
            written += 1
    for line in errors:
        print(line)
    print()
    pending = len(writes) - written
    print(
        f"{done} already redacted, {written} redacted, {pending} {'not written' if apply else 'to redact'}, {len(errors)} error(s)"
    )
    return 1 if errors else 0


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


def run() -> tuple[int, int]:
    """Return the exit status and the signal that interrupted the run, or zero."""
    received: list[int] = []
    try:
        install_handlers(received)
        return main(), 0
    except KeyboardInterrupt:
        signum = received[0] if received else signal.SIGINT
        with contextlib.suppress(OSError):
            print(f"Interrupted by {signal.Signals(signum).name}.")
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


if __name__ == "__main__":
    finish(*run())
