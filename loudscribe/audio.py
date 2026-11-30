"""Small ffmpeg helpers."""
import hashlib
import json
import re
import subprocess

import numpy as np

# Integer PCM codecs supported for lossless FLAC archival (up to 24-bit).
INT_PCM_CODECS = {
    "pcm_u8", "pcm_s8",
    "pcm_s16le", "pcm_s16be",
    "pcm_s24le", "pcm_s24be",
}
FLOAT_PCM_CODECS = {"pcm_f32le", "pcm_f32be", "pcm_f64le", "pcm_f64be"}
LOSSLESS_CODECS = INT_PCM_CODECS | {"flac", "alac", "pcm_s32le", "pcm_s32be"}


class Error(Exception):
    """ffmpeg couldn't read or write a file; the message is ffmpeg's first error line (the cause)."""


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode:
        err = r.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Error(first_error(err) or f"{cmd[0]} failed (exit code {r.returncode})")
    return r.stdout


def first_error(lines):
    """ffmpeg's first error line (the cause), without its "[stream @ 0x…] " prefix."""
    return re.sub(r"^\[[^]]*\] ", "", lines[0]) if lines else ""


def ffmpeg(*args):
    _run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args])


def _int_val(value, default=0):
    try:
        v = int(value)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _float_val(value, default=0.0):
    try:
        v = float(value)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def probe_audio(path):
    """Inspect audio streams with ffprobe. Returns metadata for stream a:0, or None if unreadable
    or if the file has no audio stream (e.g. a mute video file)."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a",
         "-show_entries", "stream=codec_name,sample_fmt,sample_rate,channels,bits_per_raw_sample,bits_per_sample,duration",
         "-of", "json", str(path)],
        capture_output=True, text=True,
    )
    if r.returncode:
        return None
    try:
        streams = json.loads(r.stdout).get("streams") or []
    except ValueError:
        return None
    if not streams:
        return None
    s = streams[0]
    bit_depth = _int_val(s.get("bits_per_raw_sample")) or _int_val(s.get("bits_per_sample"))
    return {
        "codec_name": (s.get("codec_name") or "").lower(),
        "sample_fmt": (s.get("sample_fmt") or "").lower(),
        "sample_rate": _int_val(s.get("sample_rate")),
        "channels": _int_val(s.get("channels")),
        "bit_depth": bit_depth,
        "duration": _float_val(s.get("duration")),
        "audio_streams": len(streams),
    }


def canonical_pcm_codec(info):
    """Canonical little-endian integer PCM codec for bit-exact MD5 hashing at native bit depth."""
    codec = (info or {}).get("codec_name", "")
    depth = (info or {}).get("bit_depth", 0)
    if codec in ("pcm_u8", "pcm_s8") or depth == 8:
        return "pcm_u8"
    if depth <= 16:
        return "pcm_s16le"
    if depth <= 24:
        return "pcm_s24le"
    return "pcm_s32le"


def pcm_md5(path, pcm_codec="pcm_s16le"):
    """MD5 hex digest of decoded audio stream a:0 in the given canonical PCM format."""
    raw = _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-i", str(path), "-map", "0:a:0", "-vn", "-c:a", pcm_codec, "-f", "md5", "-",
    ])
    line = raw.decode("ascii", "replace").strip()
    if not line.startswith("MD5="):
        raise Error(f"unexpected md5 output from ffmpeg: {line!r}")
    return line[4:].strip().lower()


def sha256_ends(path):
    """Size and SHA-256 of the first and last MiB: cheap, and enough to tell files apart."""
    h, size = hashlib.sha256(), path.stat().st_size
    with open(path, "rb") as f:
        h.update(f.read(1 << 20))
        f.seek(max(0, size - (1 << 20)))
        h.update(f.read(1 << 20))
    return size, h.hexdigest()


def duration(path):
    """Length in seconds, or 0.0 if ffprobe can't read the file (e.g. still copying)."""
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        val = float(r.stdout.strip())
        if val > 0:
            return val
    except ValueError:
        pass
    info = probe_audio(path)
    return info["duration"] if info else 0.0


def sample_rate(path):
    info = probe_audio(path)
    return info["sample_rate"] if info and info["sample_rate"] else 44100


def channels(path):
    info = probe_audio(path)
    return info["channels"] if info and info["channels"] else 1


def to_mono_args(path):
    """Average two channels to one (plain -ac 1 sums them, +3 dB); mono passes through."""
    if channels(path) == 2:
        return ["-af", "pan=mono|c0=0.5*c0+0.5*c1"]
    return ["-ac", "1"]


def load_mono(path, sr):
    raw = _run(["ffmpeg", "-loglevel", "error", "-nostdin", "-i", str(path),
                "-map", "0:a:0", "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"])
    return np.frombuffer(raw, dtype=np.float32)
