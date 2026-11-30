"""Explicit post-run export: copy clean deliverables from a local night results folder to a chosen
destination (e.g. alongside the original recordings) with SHA-256 verification."""
import hashlib
import json
import os
from pathlib import Path

from .archive import _fmt_bytes
from .session import COMBINED, TECH, plural, run_lock

DELIVERABLE_FILES = ("viewer.html", "transcript.txt", COMBINED, "WHERE_THINGS_ARE.txt")
JUNK_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", "run.lock"}
CHUNK_BYTES = 1 << 20


def _is_junk(path):
    name = path.name
    return (name in JUNK_NAMES or name.startswith("._") or name.endswith(".pid")
            or path.is_symlink())


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def _is_session_dir(path):
    return (
        (path / "viewer.html").is_file()
        or (path / TECH / "index.json").is_file()
        or (path / "index.json").is_file()
    )


def _collect_files(src_dir, include_technical=False):
    """Return sorted list of (relative_path, absolute_source_path) pairs to export."""
    items = []
    for name in DELIVERABLE_FILES:
        p = src_dir / name
        if p.is_file() and not _is_junk(p):
            items.append((Path(name), p))
    dirs = ["recordings"] + ([TECH] if include_technical else [])
    for dname in dirs:
        root = src_dir / dname
        if not root.is_dir() or root.is_symlink():
            continue
        for p in sorted(root.rglob("*")):
            if p.is_dir() or _is_junk(p):
                continue
            rel = p.relative_to(src_dir)
            if any(_is_junk(part) for part in p.parents if part != src_dir and part.is_relative_to(src_dir)):
                continue
            items.append((rel, p))
    return items


def export_session(src_dir, dest_dir, *, include_technical=False, overwrite=False, as_json=False):
    """Copy clean deliverables from src_dir to dest_dir with atomic writes and SHA-256 verification.

    Returns (summary_dict, exit_code).
    """
    src_dir = Path(src_dir).expanduser().resolve()
    dest_dir = Path(dest_dir).expanduser().resolve()

    if not src_dir.is_dir():
        raise SystemExit(f"Not a folder: {src_dir}")
    if not _is_session_dir(src_dir):
        raise SystemExit(f"Not a loudscribe results folder: {src_dir}")
    if dest_dir.exists() and not dest_dir.is_dir():
        raise SystemExit(f"Destination is not a folder: {dest_dir}")
    if dest_dir == src_dir or dest_dir.is_relative_to(src_dir):
        raise SystemExit("Destination cannot be the same as or inside the results folder.")

    busy = (f"Another loudscribe run is currently processing {src_dir.name}. "
            f"Wait for it to finish before exporting.")
    lock_ctx = run_lock(src_dir, busy) if (src_dir / TECH).is_dir() else _noop_ctx()

    with lock_ctx:
        items = _collect_files(src_dir, include_technical=include_technical)
        if not items:
            raise SystemExit(f"No deliverables found in {src_dir}")
        dest_dir.mkdir(parents=True, exist_ok=True)

        entries = []
        copied = skipped = failed = 0
        bytes_copied = 0

        for rel, src_file in items:
            dst_file = dest_dir / rel
            try:
                src_hash = _sha256(src_file)
                st = src_file.stat()
            except OSError as e:
                failed += 1
                entries.append({"file": rel.as_posix(), "status": "failed", "reason": str(e)})
                continue

            if dst_file.exists():
                try:
                    if dst_file.is_file() and not dst_file.is_symlink() and _sha256(dst_file) == src_hash:
                        skipped += 1
                        entries.append({
                            "file": rel.as_posix(), "status": "skipped",
                            "bytes": st.st_size, "sha256": src_hash,
                            "reason": "already up to date",
                        })
                        continue
                except OSError:
                    pass
                if not overwrite:
                    failed += 1
                    entries.append({
                        "file": rel.as_posix(), "status": "failed",
                        "reason": "destination exists with different content (pass --overwrite to replace)",
                    })
                    continue

            dst_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst_file.with_name(f"{dst_file.name}.tmp")
            try:
                with open(src_file, "rb") as rf, open(tmp, "wb") as wf:
                    while chunk := rf.read(CHUNK_BYTES):
                        wf.write(chunk)
                    wf.flush()
                    os.fsync(wf.fileno())
                dst_hash = _sha256(tmp)
                if dst_hash != src_hash:
                    raise OSError(f"SHA-256 verification failed ({src_hash} != {dst_hash})")
                os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
                tmp.replace(dst_file)
                copied += 1
                bytes_copied += st.st_size
                entries.append({
                    "file": rel.as_posix(), "status": "copied",
                    "bytes": st.st_size, "sha256": src_hash,
                })
            except OSError as e:
                failed += 1
                entries.append({"file": rel.as_posix(), "status": "failed", "reason": str(e)})
            finally:
                tmp.unlink(missing_ok=True)

    summary = {
        "source": str(src_dir),
        "destination": str(dest_dir),
        "include_technical": include_technical,
        "copied": copied,
        "skipped": skipped,
        "failed": failed,
        "bytes_copied": bytes_copied,
        "files": entries,
    }

    if as_json:
        print(json.dumps(summary, indent=1))
    else:
        _print_summary(summary)

    if failed and not (copied or skipped):
        code = 1
    elif failed:
        code = 2
    else:
        code = 0
    return summary, code


class _noop_ctx:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _print_summary(summary):
    print(f"Export {Path(summary['source']).name} → {summary['destination']}:")
    for e in summary["files"]:
        st = e["status"]
        if st == "copied":
            print(f"  {e['file']} · {_fmt_bytes(e['bytes'])} · SHA-256 verified")
        elif st == "skipped":
            print(f"  {e['file']} · already up to date (SHA-256 matched)")
        else:
            print(f"  {e['file']} · FAILED ({e['reason']})")
    parts = [f"{plural(summary['copied'], 'file')} copied"]
    if summary["skipped"]:
        parts.append(f"{summary['skipped']} already up to date")
    if summary["failed"]:
        parts.append(f"{summary['failed']} failed")
    line = ", ".join(parts)
    if summary["bytes_copied"]:
        line += f" · {_fmt_bytes(summary['bytes_copied'])} verified"
    print(f"Summary: {line}")
