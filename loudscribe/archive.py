"""Opt-in lossless archival: convert uncompressed integer-PCM WAV/AIFF files to FLAC level 8
with bit-exact decoded PCM MD5 verification, timestamp preservation, and an audit log."""
import datetime as dt
import json
import os
import time
from pathlib import Path

from . import audio
from .session import plural

ARCHIVE_EXTS = {".wav", ".aif", ".aiff"}
ARCHIVE_LOG = "loudscribe-archive.log"


def _fmt_bytes(n):
    units = ("B", "KB", "MB", "GB", "TB")
    val = float(abs(n))
    for u in units:
        if val < 1024 or u == units[-1]:
            sign = "-" if n < 0 else ""
            return f"{sign}{val:.1f} {u}" if u != "B" else f"{sign}{int(val)} B"
        val /= 1024


def _stream_compatible(src_info, dst_info):
    if not dst_info:
        return False
    if src_info["sample_rate"] != dst_info["sample_rate"]:
        return False
    if src_info["channels"] != dst_info["channels"]:
        return False
    if src_info["bit_depth"] and dst_info["bit_depth"] and src_info["bit_depth"] != dst_info["bit_depth"]:
        return False
    return True


def _check_eligible(src, info):
    """Return None if src is eligible for lossless FLAC archival, else a skip reason string."""
    if info is None:
        return "couldn't read audio stream"
    codec = info["codec_name"]
    if codec in audio.FLOAT_PCM_CODECS:
        return f"floating-point PCM ({codec}); skipped to avoid precision loss"
    if codec not in audio.INT_PCM_CODECS:
        return f"not supported integer PCM ({codec}); skipped"
    if info["audio_streams"] > 1:
        return f"multiple audio streams ({info['audio_streams']}); skipped"
    if not (1 <= info["channels"] <= 8):
        return f"unsupported channel count ({info['channels']}); FLAC supports 1–8"
    return None


def find_archive_record(folder, dst_name):
    """Return the most recent verified archival log entry for dst_name in folder, or None."""
    log_path = Path(folder) / ARCHIVE_LOG
    if not log_path.is_file():
        return None
    found = None
    try:
        for line in log_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("dst") == dst_name and rec.get("status") in ("converted", "replaced") and rec.get("pcm_md5"):
                found = rec
    except OSError:
        return None
    return found


def archive(folder, *, replace=False, dry_run=False, as_json=False, stability_wait=2.0):
    """Archive integer-PCM WAV/AIFF files in folder to lossless FLAC (-compression_level 8).

    Non-destructive by default; deletes source files only when replace=True AND decoded PCM MD5
    matches 100%. Returns (summary_dict, exit_code).
    """
    folder = Path(folder)
    candidates = [
        p for p in sorted(folder.iterdir())
        if not p.name.startswith(".") and p.is_file() and p.suffix.lower() in ARCHIVE_EXTS
    ]

    if candidates and not dry_run and stability_wait > 0:
        sizes = {}
        for p in candidates:
            try:
                sizes[p] = p.stat().st_size
            except OSError:
                sizes[p] = -1
        time.sleep(stability_wait)
        copying = []
        for p, s in sizes.items():
            try:
                if p.stat().st_size != s:
                    copying.append(p.name)
            except OSError:
                copying.append(p.name)
        if copying:
            raise SystemExit(
                f"Still being copied: {', '.join(copying)}. Wait for the copy to finish, then re-run."
            )

    entries = []
    converted = skipped = failed = replaced_count = 0
    src_bytes_total = dst_bytes_total = 0

    for src in candidates:
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        try:
            st = src.stat()
        except OSError as e:
            failed += 1
            entries.append({"timestamp": now, "status": "failed", "src": src.name, "reason": str(e)})
            continue

        if st.st_size == 0:
            skipped += 1
            entries.append({"timestamp": now, "status": "skipped", "src": src.name, "reason": "empty file"})
            continue

        info = audio.probe_audio(src)
        reason = _check_eligible(src, info)
        if reason:
            skipped += 1
            entries.append({
                "timestamp": now, "status": "skipped", "src": src.name,
                "codec": info["codec_name"] if info else None, "reason": reason,
            })
            continue

        dst = src.with_suffix(".flac")
        pcm_codec = audio.canonical_pcm_codec(info)

        if dst.exists():
            if not replace:
                skipped += 1
                entries.append({
                    "timestamp": now, "status": "skipped", "src": src.name, "dst": dst.name,
                    "codec": info["codec_name"], "reason": f"{dst.name} already exists",
                })
                continue
            if dry_run:
                entries.append({
                    "timestamp": now, "status": "dry_run", "src": src.name, "dst": dst.name,
                    "codec": info["codec_name"], "action": "verify_and_replace",
                })
                continue
            try:
                dst_info = audio.probe_audio(dst)
                if not _stream_compatible(info, dst_info):
                    raise audio.Error(f"existing {dst.name} stream format does not match {src.name}")
                src_size, src_ends = audio.sha256_ends(src)
                src_dur = round(audio.duration(src), 2)
                src_md5 = audio.pcm_md5(src, pcm_codec)
                dst_md5 = audio.pcm_md5(dst, pcm_codec)
                if src_md5 != dst_md5:
                    raise audio.Error(
                        f"existing {dst.name} PCM MD5 does not match {src.name}; left both untouched"
                    )
                os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))
                dst_size = dst.stat().st_size
                src.unlink()
                converted += 1
                replaced_count += 1
                src_bytes_total += src_size
                dst_bytes_total += dst_size
                entries.append({
                    "timestamp": now, "status": "replaced", "src": src.name, "dst": dst.name,
                    "codec": info["codec_name"], "pcm_codec": pcm_codec, "pcm_md5": src_md5,
                    "src_size": src_size, "src_sha256_ends": src_ends, "dst_size": dst_size,
                    "duration": src_dur, "replaced": True,
                })
            except (audio.Error, OSError) as e:
                failed += 1
                entries.append({
                    "timestamp": now, "status": "failed", "src": src.name, "dst": dst.name,
                    "codec": info["codec_name"], "reason": str(e),
                })
            continue

        if dry_run:
            entries.append({
                "timestamp": now, "status": "dry_run", "src": src.name, "dst": dst.name,
                "codec": info["codec_name"], "src_size": st.st_size,
                "action": "convert_and_replace" if replace else "convert",
            })
            continue

        tmp = src.with_name(f"{src.stem}.flac.tmp")
        try:
            src_size, src_ends = audio.sha256_ends(src)
            src_dur = round(audio.duration(src), 2)
            src_md5 = audio.pcm_md5(src, pcm_codec)
            audio.ffmpeg(
                "-i", str(src), "-map", "0:a:0", "-vn",
                "-c:a", "flac", "-compression_level", "8", "-map_metadata", "0",
                "-f", "flac", str(tmp),
            )
            tmp_info = audio.probe_audio(tmp)
            if not _stream_compatible(info, tmp_info):
                raise audio.Error("encoded FLAC stream parameters do not match source")
            tmp_md5 = audio.pcm_md5(tmp, pcm_codec)
            if tmp_md5 != src_md5:
                raise audio.Error(f"PCM MD5 mismatch ({src_md5} != {tmp_md5})")
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
            tmp.replace(dst)
            dst_size = dst.stat().st_size
            did_replace = False
            if replace:
                src.unlink()
                did_replace = True
                replaced_count += 1
            converted += 1
            src_bytes_total += src_size
            dst_bytes_total += dst_size
            entries.append({
                "timestamp": now, "status": "converted", "src": src.name, "dst": dst.name,
                "codec": info["codec_name"], "pcm_codec": pcm_codec, "pcm_md5": src_md5,
                "src_size": src_size, "src_sha256_ends": src_ends, "dst_size": dst_size,
                "duration": src_dur, "replaced": did_replace,
            })
        except (audio.Error, OSError) as e:
            failed += 1
            entries.append({
                "timestamp": now, "status": "failed", "src": src.name, "dst": dst.name,
                "codec": info["codec_name"], "reason": str(e),
            })
        finally:
            tmp.unlink(missing_ok=True)

    log_path = folder / ARCHIVE_LOG
    if not dry_run and entries:
        with open(log_path, "a", encoding="utf-8") as lf:
            for e in entries:
                lf.write(json.dumps(e) + "\n")

    bytes_saved = src_bytes_total - dst_bytes_total
    pct = round(100.0 * bytes_saved / src_bytes_total, 1) if src_bytes_total > 0 else 0.0
    summary = {
        "folder": str(folder),
        "dry_run": dry_run,
        "replace": replace,
        "converted": converted,
        "replaced": replaced_count,
        "skipped": skipped,
        "failed": failed,
        "source_bytes": src_bytes_total,
        "flac_bytes": dst_bytes_total,
        "bytes_saved": bytes_saved,
        "reduction_pct": pct,
        "audit_log": str(log_path) if (not dry_run and entries) else None,
        "files": entries,
    }

    if as_json:
        print(json.dumps(summary, indent=1))
    else:
        _print_summary(folder, summary)

    if failed and not converted:
        code = 1
    elif failed:
        code = 2
    else:
        code = 0
    return summary, code


def _print_summary(folder, summary):
    if not summary["files"]:
        print(f"{folder.name}: no WAV/AIFF files to archive.")
        return
    prefix = "Dry run — " if summary["dry_run"] else ""
    print(f"{prefix}{folder.name}:")
    for e in summary["files"]:
        st = e["status"]
        if st in ("converted", "replaced"):
            saved = e["src_size"] - e["dst_size"]
            pct = 100.0 * saved / e["src_size"] if e["src_size"] else 0.0
            tag = "replaced original" if e.get("replaced") else "original kept"
            print(f"  {e['src']} → {e['dst']} · {_fmt_bytes(e['src_size'])} → {_fmt_bytes(e['dst_size'])} "
                  f"(-{pct:.1f}%) · PCM MD5 verified · {tag}")
        elif st == "dry_run":
            print(f"  {e['src']} → {e['dst']} · would {e['action'].replace('_', ' ')} ({e['codec']})")
        elif st == "skipped":
            print(f"  {e['src']} · skipped ({e['reason']})")
        else:
            print(f"  {e['src']} · FAILED ({e['reason']})")
    if summary["dry_run"]:
        return
    parts = [f"{plural(summary['converted'], 'file')} archived"]
    if summary["skipped"]:
        parts.append(f"{summary['skipped']} skipped")
    if summary["failed"]:
        parts.append(f"{summary['failed']} failed")
    line = ", ".join(parts)
    if summary["source_bytes"] > 0:
        line += (f" · saved {_fmt_bytes(summary['bytes_saved'])} "
                 f"({summary['reduction_pct']:.1f}% reduction)")
    print(f"Summary: {line}")
    if summary["audit_log"]:
        print(f"Audit log: {summary['audit_log']}")
    if summary["converted"] and not summary["replace"]:
        print("Note: original files were kept alongside the new .flac files. Move the originals out "
              "or re-run with --replace before running `loudscribe process` on this folder so they "
              "aren't processed twice.")
