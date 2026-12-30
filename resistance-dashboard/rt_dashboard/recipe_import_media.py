"""On-demand video and screenshot extraction for recipe import.

Cheapest source first: page or caption text, then a hosted transcript, then
4–6 frames for one vision call. yt-dlp and ffmpeg run per request when they
are already installed. Nothing is installed from this module. Temporary
media lives in a temp dir that is always removed. No daemon, queue, or timer.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from email.parser import BytesParser
from email.policy import HTTP
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

MAX_MEDIA_WALL_S = 50.0
MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024
MAX_DURATION_S = 180.0
MAX_FRAMES = 6
MIN_FRAMES = 4
DEFAULT_FRAMES = 5
MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024
MAX_SCREENSHOT_JSON_BYTES = 6 * 1024 * 1024
STREAM_CHUNK = 64 * 1024
MEDIA_LOCK_WAIT_S = 2.0
YTDLP_BIN = "yt-dlp"
FFMPEG_BIN = "ffmpeg"
FFPROBE_BIN = "ffprobe"
VISION_MODEL = os.environ.get("RECIPE_VISION_MODEL", "grok-4.3")
STT_MODEL = os.environ.get("XAI_STT_MODEL", "grok-voice-transcribe-2.0")
OPENROUTER_STT_MODEL = os.environ.get("OPENROUTER_STT_MODEL", "openai/whisper-1")
OPENROUTER_VISION_MODEL = os.environ.get("OPENROUTER_VISION_MODEL", "openai/gpt-4o-mini")
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
TOOLS_MISSING_MESSAGE = (
    "Video tools are not installed. Paste the recipe text or a screenshot."
)
MEDIA_BUSY_MESSAGE = (
    "A video import is already running. Retry in a moment, or paste the recipe text or a screenshot."
)
SCREENSHOT_TYPES = {
    "image/jpeg": "jpeg",
    "image/jpg": "jpeg",
    "image/png": "png",
    "image/webp": "webp",
}
_VIDEO_HOSTS = (
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "instagram.com",
    "www.instagram.com",
    "instagr.am",
    "tiktok.com",
    "www.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
    "m.tiktok.com",
)
_VTT_TS = re.compile(
    r"^\d{2}:\d{2}:\d{2}[.,]\d{3}\s+-->\s+\d{2}:\d{2}:\d{2}[.,]\d{3}"
)
_MEDIA_LOCK = threading.Lock()


class MediaJobError(Exception):
    def __init__(self, message: str, *, error: str = "import_failed", status: int = 400):
        super().__init__(message)
        self.message = message
        self.error = error
        self.status = status


def is_video_url(url: str) -> bool:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False
    if host in _VIDEO_HOSTS:
        return True
    return any(host.endswith("." + item) for item in _VIDEO_HOSTS if not item.startswith("www."))


def which_bin(name: str, lookup: Optional[Callable[[str], Optional[str]]] = None) -> Optional[str]:
    finder = lookup or shutil.which
    found = finder(name)
    return found if found else None


def media_tools(lookup: Optional[Callable[[str], Optional[str]]] = None) -> Dict[str, Optional[str]]:
    return {
        "yt-dlp": which_bin(YTDLP_BIN, lookup),
        "ffmpeg": which_bin(FFMPEG_BIN, lookup),
        "ffprobe": which_bin(FFPROBE_BIN, lookup),
    }


def openrouter_api_key() -> str:
    return (os.environ.get("OPENROUTER_API_KEY") or "").strip()


def transcription_credentials(user_id: str = "") -> Dict[str, Any]:
    """xAI/Grok first, then OpenRouter. No local whisper."""
    try:
        from .grok_ask import resolve_xai_credentials

        creds = resolve_xai_credentials(user_id=user_id or None)
    except Exception:
        creds = {}
    token = str((creds or {}).get("token") or "").strip()
    if token and not (creds or {}).get("expired"):
        return {"provider": "xai", "token": token, "source": creds.get("source")}
    key = openrouter_api_key()
    if key:
        return {"provider": "openrouter", "token": key, "source": "openrouter"}
    return {"provider": "", "token": "", "source": "none"}


def vision_credentials(user_id: str = "") -> Dict[str, Any]:
    return transcription_credentials(user_id)


class JobClock:
    def __init__(self, wall_s: float = MAX_MEDIA_WALL_S, now: Optional[Callable[[], float]] = None):
        self.wall_s = float(wall_s)
        self._now = now or time.monotonic
        self.started = self._now()
        self.deadline = self.started + self.wall_s

    def remaining(self) -> float:
        left = self.deadline - self._now()
        if left <= 0:
            raise MediaJobError(
                "Video import timed out. Paste the recipe text or a screenshot.",
                error="media_timeout",
                status=504,
            )
        return left


def run_media_cmd(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: Optional[str] = None,
    runner: Optional[Callable] = None,
    watch_dir: Optional[str] = None,
    max_bytes: Optional[int] = None,
) -> subprocess.CompletedProcess:
    if runner is not None:
        proc = runner(list(argv), timeout=timeout, cwd=cwd)
        if watch_dir and max_bytes is not None and _dir_size(watch_dir) > max_bytes:
            raise MediaJobError(
                "Video download exceeded the size cap. Paste the recipe text or a screenshot.",
                error="media_too_large",
                status=413,
            )
        return proc
    popen = subprocess.Popen(
        list(argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
    )
    stdout_buf: List[bytes] = []
    stderr_buf: List[bytes] = []

    def _drain(pipe, bucket: List[bytes]) -> None:
        if pipe is None:
            return
        try:
            while True:
                chunk = pipe.read(65536)
                if not chunk:
                    break
                bucket.append(chunk)
        except (OSError, ValueError):
            return

    readers = [
        threading.Thread(target=_drain, args=(popen.stdout, stdout_buf), daemon=True),
        threading.Thread(target=_drain, args=(popen.stderr, stderr_buf), daemon=True),
    ]
    for thread in readers:
        thread.start()
    deadline = time.monotonic() + max(0.1, float(timeout))

    def _finish() -> Tuple[bytes, bytes]:
        for thread in readers:
            thread.join(timeout=2)
        for pipe in (popen.stdout, popen.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        return b"".join(stdout_buf), b"".join(stderr_buf)

    try:
        while popen.poll() is None:
            if watch_dir and max_bytes is not None and _dir_size(watch_dir) > max_bytes:
                popen.kill()
                try:
                    popen.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    popen.kill()
                _finish()
                raise MediaJobError(
                    "Video download exceeded the size cap. Paste the recipe text or a screenshot.",
                    error="media_too_large",
                    status=413,
                )
            if time.monotonic() >= deadline:
                popen.kill()
                try:
                    popen.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    popen.kill()
                _finish()
                raise subprocess.TimeoutExpired(list(argv), timeout)
            time.sleep(0.05)
        stdout, stderr = _finish()
        return subprocess.CompletedProcess(list(argv), int(popen.returncode or 0), stdout, stderr)
    except Exception:
        if popen.poll() is None:
            popen.kill()
        try:
            _finish()
        except Exception:
            pass
        raise


def _decode_out(proc: subprocess.CompletedProcess) -> str:
    raw = proc.stdout or b""
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8", errors="replace")


def _decode_err(proc: subprocess.CompletedProcess) -> str:
    raw = proc.stderr or b""
    if isinstance(raw, str):
        return raw
    return raw.decode("utf-8", errors="replace")


def captions_to_text(raw: str) -> str:
    lines: List[str] = []
    seen = set()
    for ln in str(raw or "").splitlines():
        text = ln.strip()
        if not text or text.upper() == "WEBVTT" or text.isdigit() or _VTT_TS.match(text):
            continue
        if text.startswith("NOTE") or text.startswith("STYLE"):
            continue
        cleaned = re.sub(r"<[^>]+>", "", text).strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        lines.append(cleaned)
    return "\n".join(lines).strip()


def _read_text_files(directory: str, suffixes: Sequence[str]) -> str:
    parts: List[str] = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return ""
    for name in names:
        low = name.lower()
        if not any(low.endswith(suf) for suf in suffixes):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                parts.append(fh.read())
        except OSError:
            continue
    return "\n".join(parts)


def _dir_size(directory: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(directory):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
    return total


def _enforce_download_cap(directory: str) -> None:
    if _dir_size(directory) > MAX_DOWNLOAD_BYTES:
        raise MediaJobError(
            "Video download exceeded the size cap. Paste the recipe text or a screenshot.",
            error="media_too_large",
            status=413,
        )


def _is_live_info(info: dict) -> bool:
    if info.get("is_live") is True:
        return True
    status = str(info.get("live_status") or "").strip().lower()
    return status in {"is_live", "is_upcoming", "post_live"}


def _enforce_duration(info: dict) -> Optional[float]:
    if _is_live_info(info):
        raise MediaJobError(
            "Live streams cannot be imported. Paste the recipe text or a screenshot.",
            error="live_stream",
            status=400,
        )
    duration = info.get("duration")
    if duration in (None, "", 0, 0.0):
        return None
    try:
        seconds = float(duration)
    except (TypeError, ValueError):
        return None
    if seconds <= 0:
        return None
    if seconds > MAX_DURATION_S:
        raise MediaJobError(
            "Video is longer than the import cap. Paste the recipe text or a screenshot.",
            error="media_too_long",
            status=413,
        )
    return seconds


def _frame_count(requested: Optional[int] = None) -> int:
    n = DEFAULT_FRAMES if requested is None else int(requested)
    return max(MIN_FRAMES, min(MAX_FRAMES, n))


def dump_video_info(
    url: str,
    *,
    ytdlp: str,
    clock: JobClock,
    runner: Optional[Callable] = None,
    cwd: Optional[str] = None,
) -> dict:
    proc = run_media_cmd(
        [
            ytdlp,
            "--dump-json",
            "--skip-download",
            "--no-warnings",
            "--no-playlist",
            "--no-progress",
            url,
        ],
        timeout=min(20.0, clock.remaining()),
        cwd=cwd,
        runner=runner,
    )
    if proc.returncode != 0:
        raise MediaJobError(
            "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
            error="blocked_link",
        )
    try:
        info = json.loads(_decode_out(proc) or "{}")
    except json.JSONDecodeError as exc:
        raise MediaJobError(
            "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
            error="blocked_link",
        ) from exc
    if not isinstance(info, dict):
        raise MediaJobError(
            "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
            error="blocked_link",
        )
    _assert_metadata_urls_public(info)
    _enforce_duration(info)
    return info


def _assert_metadata_urls_public(info: dict) -> None:
    from .recipe_import import RecipeImportError, assert_public_http_url

    for key in ("webpage_url", "original_url", "url", "webpage_url_basename"):
        raw = str(info.get(key) or "").strip()
        if not raw or "://" not in raw:
            continue
        try:
            assert_public_http_url(raw)
        except RecipeImportError as exc:
            raise MediaJobError(
                "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
                error="ssrf_blocked",
            ) from exc


def fetch_captions(
    url: str,
    dest: str,
    *,
    ytdlp: str,
    clock: JobClock,
    runner: Optional[Callable] = None,
) -> str:
    proc = run_media_cmd(
        [
            ytdlp,
            "--skip-download",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            "en.*,en",
            "--no-warnings",
            "--no-playlist",
            "--no-progress",
            "-o",
            os.path.join(dest, "subs"),
            url,
        ],
        timeout=min(20.0, clock.remaining()),
        cwd=dest,
        runner=runner,
        watch_dir=dest,
        max_bytes=MAX_DOWNLOAD_BYTES,
    )
    del proc
    _enforce_download_cap(dest)
    blob = _read_text_files(dest, (".vtt", ".srt", ".srv3", ".json3"))
    return captions_to_text(blob)


def download_audio(
    url: str,
    dest: str,
    *,
    ytdlp: str,
    clock: JobClock,
    runner: Optional[Callable] = None,
) -> str:
    out_tmpl = os.path.join(dest, "audio.%(ext)s")
    proc = run_media_cmd(
        [
            ytdlp,
            "-f",
            "ba/bestaudio/best",
            "--max-filesize",
            str(MAX_DOWNLOAD_BYTES),
            "--no-playlist",
            "--no-warnings",
            "--no-progress",
            "-o",
            out_tmpl,
            url,
        ],
        timeout=min(25.0, clock.remaining()),
        cwd=dest,
        runner=runner,
        watch_dir=dest,
        max_bytes=MAX_DOWNLOAD_BYTES,
    )
    if proc.returncode != 0:
        raise MediaJobError(
            "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
            error="blocked_link",
        )
    _enforce_download_cap(dest)
    for name in sorted(os.listdir(dest)):
        if name.startswith("audio."):
            return os.path.join(dest, name)
    raise MediaJobError(
        "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
        error="blocked_link",
    )


def download_video_for_frames(
    url: str,
    dest: str,
    *,
    ytdlp: str,
    clock: JobClock,
    runner: Optional[Callable] = None,
) -> str:
    out_tmpl = os.path.join(dest, "video.%(ext)s")
    proc = run_media_cmd(
        [
            ytdlp,
            "-f",
            "worst[ext=mp4]/worst",
            "--max-filesize",
            str(MAX_DOWNLOAD_BYTES),
            "--no-playlist",
            "--no-warnings",
            "--no-progress",
            "-o",
            out_tmpl,
            url,
        ],
        timeout=min(25.0, clock.remaining()),
        cwd=dest,
        runner=runner,
        watch_dir=dest,
        max_bytes=MAX_DOWNLOAD_BYTES,
    )
    if proc.returncode != 0:
        raise MediaJobError(
            "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
            error="blocked_link",
        )
    _enforce_download_cap(dest)
    for name in sorted(os.listdir(dest)):
        if name.startswith("video."):
            return os.path.join(dest, name)
    raise MediaJobError(
        "This link is blocked or unreadable. Paste the recipe text or a screenshot.",
        error="blocked_link",
    )


def probe_media_duration(
    path: str,
    *,
    ffprobe: Optional[str],
    clock: JobClock,
    runner: Optional[Callable] = None,
) -> Optional[float]:
    if not ffprobe:
        return None
    proc = run_media_cmd(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            path,
        ],
        timeout=min(10.0, clock.remaining()),
        cwd=os.path.dirname(path) or None,
        runner=runner,
    )
    if proc.returncode != 0:
        return None
    try:
        seconds = float((_decode_out(proc) or "").strip().splitlines()[0])
    except (TypeError, ValueError, IndexError):
        return None
    return seconds if seconds > 0 else None


def trim_audio_to_cap(
    path: str,
    dest: str,
    *,
    ffmpeg: Optional[str],
    clock: JobClock,
    runner: Optional[Callable] = None,
) -> str:
    if not ffmpeg:
        raise MediaJobError(
            "Video duration is unknown and cannot be checked. Paste the recipe text or a screenshot.",
            error="media_too_long",
            status=413,
        )
    out = os.path.join(dest, "audio_trim.mp3")
    proc = run_media_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            path,
            "-t",
            str(int(MAX_DURATION_S)),
            "-ac",
            "1",
            out,
        ],
        timeout=min(20.0, clock.remaining()),
        cwd=dest,
        runner=runner,
        watch_dir=dest,
        max_bytes=MAX_DOWNLOAD_BYTES,
    )
    if proc.returncode != 0 or not os.path.isfile(out):
        raise MediaJobError(
            "Video is longer than the import cap. Paste the recipe text or a screenshot.",
            error="media_too_long",
            status=413,
        )
    return out


def ensure_downloaded_duration(
    path: str,
    dest: str,
    *,
    known_duration: Optional[float],
    ffprobe: Optional[str],
    ffmpeg: Optional[str],
    clock: JobClock,
    runner: Optional[Callable] = None,
    trim_if_unknown: bool = False,
) -> Tuple[str, float]:
    if known_duration is not None:
        if known_duration > MAX_DURATION_S:
            raise MediaJobError(
                "Video is longer than the import cap. Paste the recipe text or a screenshot.",
                error="media_too_long",
                status=413,
            )
        return path, known_duration
    probed = probe_media_duration(path, ffprobe=ffprobe, clock=clock, runner=runner)
    if probed is not None:
        if probed > MAX_DURATION_S:
            raise MediaJobError(
                "Video is longer than the import cap. Paste the recipe text or a screenshot.",
                error="media_too_long",
                status=413,
            )
        return path, probed
    if trim_if_unknown:
        trimmed = trim_audio_to_cap(path, dest, ffmpeg=ffmpeg, clock=clock, runner=runner)
        return trimmed, MAX_DURATION_S
    raise MediaJobError(
        "Video duration is unknown. Paste the recipe text or a screenshot.",
        error="media_too_long",
        status=413,
    )


def extract_frames(
    video_path: str,
    dest: str,
    *,
    ffmpeg: str,
    clock: JobClock,
    duration_s: float = 0.0,
    frame_count: int = DEFAULT_FRAMES,
    runner: Optional[Callable] = None,
) -> List[str]:
    n = _frame_count(frame_count)
    fps = "1"
    if duration_s and duration_s > 0:
        fps = str(max(n / duration_s, 0.05))
    pattern = os.path.join(dest, "frame_%02d.jpg")
    proc = run_media_cmd(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            video_path,
            "-vf",
            f"fps={fps}",
            "-frames:v",
            str(n),
            pattern,
        ],
        timeout=min(20.0, clock.remaining()),
        cwd=dest,
        runner=runner,
    )
    if proc.returncode != 0:
        raise MediaJobError(
            "Could not read frames from this video. Paste the recipe text or a screenshot.",
            error="frames_failed",
        )
    frames = []
    for name in sorted(os.listdir(dest)):
        if name.startswith("frame_") and name.endswith(".jpg"):
            frames.append(os.path.join(dest, name))
    if len(frames) > MAX_FRAMES:
        frames = frames[:MAX_FRAMES]
    if not frames:
        raise MediaJobError(
            "Could not read frames from this video. Paste the recipe text or a screenshot.",
            error="frames_failed",
        )
    return frames


def _http_json(
    url: str,
    *,
    token: str,
    body: bytes,
    content_type: str,
    timeout: float,
    opener: Optional[Callable] = None,
) -> dict:
    if opener is not None:
        return opener(url, token=token, body=body, content_type=content_type, timeout=timeout)
    req = Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "User-Agent": "FitDashRecipeImport/1.0",
        },
        method="POST",
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(1_000_000)
    except HTTPError as exc:
        raise MediaJobError(
            "Hosted transcription or vision is unavailable.",
            error="hosted_media_unavailable",
            status=502,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise MediaJobError(
            "Hosted transcription or vision is unavailable.",
            error="hosted_media_unavailable",
            status=502,
        ) from exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MediaJobError(
            "Hosted transcription or vision is unavailable.",
            error="hosted_media_unavailable",
            status=502,
        ) from exc
    return data if isinstance(data, dict) else {}


def _multipart_body(fields: Sequence[Tuple[str, str]], file_field: str, filename: str, content: bytes, mime: str) -> Tuple[bytes, str]:
    boundary = "----FitDash" + uuid.uuid4().hex
    chunks: List[bytes] = []
    for name, value in fields:
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"))
        chunks.append(str(value).encode("utf-8"))
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        (
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(content)
    chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def transcribe_audio_file(
    path: str,
    *,
    user_id: str = "",
    clock: Optional[JobClock] = None,
    transcribe: Optional[Callable] = None,
    http: Optional[Callable] = None,
) -> str:
    if transcribe is not None:
        text = transcribe(path)
        return str(text or "").strip()
    creds = transcription_credentials(user_id)
    if not creds.get("token"):
        raise MediaJobError(
            "Hosted transcription is unavailable.",
            error="transcription_unavailable",
            status=503,
        )
    with open(path, "rb") as fh:
        audio = fh.read(MAX_DOWNLOAD_BYTES + 1)
    if len(audio) > MAX_DOWNLOAD_BYTES:
        raise MediaJobError(
            "Video download exceeded the size cap. Paste the recipe text or a screenshot.",
            error="media_too_large",
            status=413,
        )
    if clock is not None:
        timeout = clock.remaining()
    else:
        timeout = 20.0
    ext = os.path.splitext(path)[1].lstrip(".").lower() or "mp3"
    mime = {
        "mp3": "audio/mpeg",
        "m4a": "audio/mp4",
        "wav": "audio/wav",
        "ogg": "audio/ogg",
        "opus": "audio/opus",
        "webm": "audio/webm",
        "aac": "audio/aac",
    }.get(ext, "application/octet-stream")
    if creds["provider"] == "xai":
        from .grok_ask import XAI_API_BASE

        body, ctype = _multipart_body(
            [("model", STT_MODEL), ("language", "en"), ("format", "true")],
            "file",
            os.path.basename(path) or f"audio.{ext}",
            audio,
            mime,
        )
        data = _http_json(
            f"{XAI_API_BASE}/stt",
            token=str(creds["token"]),
            body=body,
            content_type=ctype,
            timeout=timeout,
            opener=http,
        )
        return str(data.get("text") or "").strip()
    payload = json.dumps(
        {
            "model": OPENROUTER_STT_MODEL,
            "input_audio": {
                "data": base64.b64encode(audio).decode("ascii"),
                "format": ext if ext in {"wav", "mp3", "flac", "m4a", "ogg", "webm", "aac"} else "mp3",
            },
            "language": "en",
        }
    ).encode("utf-8")
    data = _http_json(
        f"{OPENROUTER_BASE}/audio/transcriptions",
        token=str(creds["token"]),
        body=payload,
        content_type="application/json",
        timeout=timeout,
        opener=http,
    )
    return str(data.get("text") or "").strip()


def _image_data_url(raw: bytes, mime: str) -> str:
    kind = mime if mime in SCREENSHOT_TYPES else "image/jpeg"
    return f"data:{kind};base64,{base64.b64encode(raw).decode('ascii')}"


def sniff_image_mime(raw: bytes, declared: str = "") -> str:
    declared = (declared or "").split(";")[0].strip().lower()
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if declared in SCREENSHOT_TYPES:
        return "image/jpeg" if declared == "image/jpg" else declared
    raise MediaJobError(
        "Screenshot must be a JPEG, PNG, or WebP image.",
        error="bad_screenshot",
    )


def parse_recipe_from_images(
    images: Sequence[Tuple[bytes, str]],
    *,
    user_id: str = "",
    chat: Optional[Callable] = None,
    http: Optional[Callable] = None,
    clock: Optional[JobClock] = None,
) -> dict:
    """One vision call. Returns the same parsed recipe shape as PR 1."""
    from .recipe_import import _text_list, _yield_servings, parse_plain_recipe_text

    if not images:
        raise MediaJobError(
            "Could not parse the recipe. Paste the recipe text or a screenshot.",
            error="unreadable",
        )
    if len(images) > MAX_FRAMES:
        images = list(images)[:MAX_FRAMES]
    prompt = (
        "Extract a recipe as JSON only with keys name, yield_servings, "
        "ingredients (array of strings with amounts), instructions (array of strings). "
        "Read only what is visible. Do not invent ingredients."
    )
    content: List[dict] = [{"type": "text", "text": prompt}]
    for raw, mime in images:
        content.append(
            {
                "type": "image_url",
                "image_url": {"url": _image_data_url(raw, mime), "detail": "high"},
            }
        )
    messages = [{"role": "user", "content": content}]

    def _parse_answer(answer: str) -> dict:
        blob = str(answer or "").strip()
        if blob.startswith("```"):
            blob = re.sub(r"^```(?:json)?", "", blob).strip()
            blob = re.sub(r"```$", "", blob).strip()
        try:
            data = json.loads(blob)
        except json.JSONDecodeError:
            parsed = parse_plain_recipe_text(answer)
            if parsed:
                return parsed
            raise MediaJobError(
                "Could not parse the recipe. Paste the recipe text or a screenshot.",
                error="unreadable",
            )
        if not isinstance(data, dict):
            raise MediaJobError(
                "Could not parse the recipe. Paste the recipe text or a screenshot.",
                error="unreadable",
            )
        ingredients = _text_list(data.get("ingredients") or data.get("ingredient_lines"))
        steps = _text_list(data.get("instructions") or data.get("steps"))
        if not ingredients:
            raise MediaJobError(
                "Could not parse the recipe. Paste the recipe text or a screenshot.",
                error="unreadable",
            )
        return {
            "name": str(data.get("name") or "").strip() or "Imported recipe",
            "yield_servings": _yield_servings(data.get("yield_servings") or data.get("servings")),
            "ingredient_lines": ingredients,
            "instructions": steps
            or ["Cook the listed ingredients together until they are one dish."],
        }

    timeout = None if clock is None else clock.remaining()
    if chat is not None:
        kwargs = {
            "max_tokens": 1200,
            "temperature": 0.1,
            "user_id": user_id or None,
            "model": VISION_MODEL,
        }
        if timeout is not None:
            kwargs["timeout"] = timeout
        result = chat(messages, **kwargs)
        answer = str((result or {}).get("answer") or result or "")
        return _parse_answer(answer)

    creds = vision_credentials(user_id)
    if timeout is None:
        timeout = 25.0
    if creds.get("provider") == "xai" and creds.get("token"):
        from .grok_ask import GrokAskError, chat_completions

        try:
            result = chat_completions(
                messages,
                model=VISION_MODEL,
                max_tokens=1200,
                temperature=0.1,
                user_id=user_id or None,
                timeout=timeout,
            )
        except GrokAskError as exc:
            raise MediaJobError(
                str(exc) or "Recipe parse is unavailable.",
                error=getattr(exc, "kind", "") or "llm_parse_failed",
                status=int(getattr(exc, "status", 0) or 502),
            ) from exc
        answer = str((result or {}).get("answer") or "")
        return _parse_answer(answer)
    if creds.get("provider") == "openrouter" and creds.get("token"):
        payload = json.dumps(
            {
                "model": OPENROUTER_VISION_MODEL,
                "messages": messages,
                "max_tokens": 1200,
                "temperature": 0.1,
            }
        ).encode("utf-8")
        data = _http_json(
            f"{OPENROUTER_BASE}/chat/completions",
            token=str(creds["token"]),
            body=payload,
            content_type="application/json",
            timeout=timeout,
            opener=http,
        )
        try:
            answer = str(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, TypeError) as exc:
            raise MediaJobError(
                "Could not parse the recipe. Paste the recipe text or a screenshot.",
                error="unreadable",
            )
        return _parse_answer(answer)
    raise MediaJobError(
        "Vision parse is unavailable. Paste the recipe text or a screenshot.",
        error="vision_unavailable",
        status=503,
    )


def _caption_blob(info: dict, captions: str) -> str:
    parts = [
        str(info.get("title") or "").strip(),
        str(info.get("description") or "").strip(),
        str(captions or "").strip(),
    ]
    return "\n\n".join(p for p in parts if p)


def _try_parse_text(
    text: str,
    *,
    user_id: str,
    chat: Optional[Callable],
    allow_llm: bool,
    clock: Optional[JobClock] = None,
) -> Optional[dict]:
    from .recipe_import import RecipeImportError, parse_plain_recipe_text, parse_recipe_with_llm

    parsed = parse_plain_recipe_text(text)
    if parsed:
        return parsed
    if not allow_llm or not str(text or "").strip():
        return None
    timeout = None if clock is None else clock.remaining()
    try:
        return parse_recipe_with_llm(text, user_id=user_id, chat=chat, timeout=timeout)
    except RecipeImportError as exc:
        if getattr(exc, "error", "") == "timeout" or getattr(exc, "status", 0) == 504:
            raise MediaJobError(
                "Video import timed out. Paste the recipe text or a screenshot.",
                error="media_timeout",
                status=504,
            ) from exc
        return None


def extract_video_recipe(
    url: str,
    *,
    user_id: str = "",
    html: str = "",
    chat: Optional[Callable] = None,
    transcribe: Optional[Callable] = None,
    vision_chat: Optional[Callable] = None,
    runner: Optional[Callable] = None,
    lookup: Optional[Callable[[str], Optional[str]]] = None,
    clock: Optional[JobClock] = None,
    frame_count: int = DEFAULT_FRAMES,
    http: Optional[Callable] = None,
) -> Tuple[dict, str, str]:
    """Return (parsed, stage, raw_extract) for a video URL."""
    from .recipe_import import BLOCKED_MESSAGE, extract_jsonld_recipe, html_to_text, parse_plain_recipe_text

    clock = clock or JobClock()
    if html:
        jsonld = extract_jsonld_recipe(html)
        if jsonld and jsonld.get("ingredient_lines"):
            return jsonld, "jsonld", html
        page_text = html_to_text(html)
        parsed = parse_plain_recipe_text(page_text)
        if parsed:
            return parsed, "page_text", page_text

    tools = media_tools(lookup)
    ytdlp = tools.get("yt-dlp")
    ffmpeg = tools.get("ffmpeg")
    ffprobe = tools.get("ffprobe")
    known_duration: Optional[float] = None
    if not ytdlp:
        if html:
            parsed = _try_parse_text(
                html_to_text(html),
                user_id=user_id,
                chat=chat,
                allow_llm=True,
                clock=clock,
            )
            if parsed:
                return parsed, "page_text", html_to_text(html)
        raise MediaJobError(TOOLS_MISSING_MESSAGE, error="media_tools_missing", status=503)

    acquired = _MEDIA_LOCK.acquire(timeout=MEDIA_LOCK_WAIT_S)
    if not acquired:
        raise MediaJobError(MEDIA_BUSY_MESSAGE, error="media_busy", status=429)
    tmp = None
    try:
        tmp = tempfile.TemporaryDirectory(prefix="fitdash-recipe-")
        dest = tmp.name
        info = dump_video_info(url, ytdlp=ytdlp, clock=clock, runner=runner, cwd=dest)
        known_duration = _enforce_duration(info)
        captions = fetch_captions(url, dest, ytdlp=ytdlp, clock=clock, runner=runner)
        caption_text = _caption_blob(info, captions)
        parsed = _try_parse_text(
            caption_text, user_id=user_id, chat=chat, allow_llm=True, clock=clock
        )
        if parsed:
            return parsed, "caption", caption_text

        transcript = ""
        creds = transcription_credentials(user_id)
        can_transcribe = bool(transcribe) or bool(creds.get("token"))
        if can_transcribe:
            try:
                audio_path = download_audio(url, dest, ytdlp=ytdlp, clock=clock, runner=runner)
                audio_path, known_duration = ensure_downloaded_duration(
                    audio_path,
                    dest,
                    known_duration=known_duration,
                    ffprobe=ffprobe,
                    ffmpeg=ffmpeg,
                    clock=clock,
                    runner=runner,
                    trim_if_unknown=True,
                )
                transcript = transcribe_audio_file(
                    audio_path,
                    user_id=user_id,
                    clock=clock,
                    transcribe=transcribe,
                    http=http,
                )
            except MediaJobError as exc:
                if exc.error in {
                    "blocked_link",
                    "media_too_large",
                    "media_too_long",
                    "media_timeout",
                    "media_busy",
                }:
                    raise
                transcript = ""
            parsed = _try_parse_text(
                transcript, user_id=user_id, chat=chat, allow_llm=True, clock=clock
            )
            if parsed:
                return parsed, "transcript", transcript

        if caption_text and not can_transcribe:
            parsed = _try_parse_text(
                caption_text, user_id=user_id, chat=chat, allow_llm=True, clock=clock
            )
            if parsed:
                return parsed, "caption", caption_text

        if not ffmpeg:
            raise MediaJobError(
                TOOLS_MISSING_MESSAGE if not caption_text else BLOCKED_MESSAGE,
                error="media_tools_missing" if not caption_text else "blocked_link",
                status=503 if not caption_text else 400,
            )
        video_path = download_video_for_frames(url, dest, ytdlp=ytdlp, clock=clock, runner=runner)
        video_path, duration = ensure_downloaded_duration(
            video_path,
            dest,
            known_duration=known_duration,
            ffprobe=ffprobe,
            ffmpeg=ffmpeg,
            clock=clock,
            runner=runner,
            trim_if_unknown=False,
        )
        frame_paths = extract_frames(
            video_path,
            dest,
            ffmpeg=ffmpeg,
            clock=clock,
            duration_s=duration,
            frame_count=frame_count,
            runner=runner,
        )
        images = []
        for path in frame_paths[:MAX_FRAMES]:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_SCREENSHOT_BYTES + 1)
            if len(raw) > MAX_SCREENSHOT_BYTES:
                continue
            images.append((raw, "image/jpeg"))
        parsed = parse_recipe_from_images(
            images,
            user_id=user_id,
            chat=vision_chat or chat,
            http=http,
            clock=clock,
        )
        return parsed, "frames", f"frames:{len(images)}"
    except subprocess.TimeoutExpired as exc:
        raise MediaJobError(
            "Video import timed out. Paste the recipe text or a screenshot.",
            error="media_timeout",
            status=504,
        ) from exc
    except MediaJobError:
        raise
    except Exception as exc:
        raise MediaJobError(BLOCKED_MESSAGE, error="blocked_link") from exc
    finally:
        if tmp is not None:
            tmp.cleanup()
        _MEDIA_LOCK.release()


def parse_screenshot_recipe(
    raw: bytes,
    *,
    mime: str = "",
    user_id: str = "",
    chat: Optional[Callable] = None,
    http: Optional[Callable] = None,
) -> Tuple[dict, str, str]:
    if not raw:
        raise MediaJobError("Screenshot is empty.", error="bad_screenshot")
    if len(raw) > MAX_SCREENSHOT_BYTES:
        raise MediaJobError("Screenshot is too large.", error="body_too_large", status=413)
    kind = sniff_image_mime(raw, mime)
    parsed = parse_recipe_from_images(
        [(raw, kind)],
        user_id=user_id,
        chat=chat,
        http=http,
        clock=JobClock(),
    )
    return parsed, "screenshot", f"screenshot:{kind}:{len(raw)}"


def read_bounded_stream(rfile, length: Optional[int], limit: int) -> bytes:
    """Read at most ``limit`` bytes. Never slurp an unbounded body."""
    if length is not None and length > limit:
        raise MediaJobError("Request body too large.", error="body_too_large", status=413)
    buf = bytearray()
    remaining = length
    while True:
        if remaining is not None and remaining <= 0:
            break
        chunk_n = STREAM_CHUNK if remaining is None else min(STREAM_CHUNK, remaining)
        chunk = rfile.read(chunk_n)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > limit:
            raise MediaJobError("Request body too large.", error="body_too_large", status=413)
        if remaining is not None:
            remaining -= len(chunk)
    return bytes(buf)


def _header(headers, name: str) -> str:
    if headers is None:
        return ""
    if hasattr(headers, "get"):
        return str(headers.get(name) or headers.get(name.lower()) or "")
    return ""


def parse_content_length(headers) -> Optional[int]:
    raw = _header(headers, "Content-Length")
    if raw is None or raw == "":
        return None
    try:
        length = int(raw)
    except (TypeError, ValueError) as exc:
        raise MediaJobError("invalid Content-Length", error="invalid Content-Length") from exc
    if length < 0:
        raise MediaJobError("invalid Content-Length", error="invalid Content-Length")
    return length


def import_body_limit(content_type: str, length: Optional[int]) -> int:
    ctype = (content_type or "").lower()
    if "multipart/form-data" in ctype:
        return MAX_SCREENSHOT_BYTES + 64 * 1024
    # JSON preview may carry a screenshot; stream up to the screenshot JSON cap,
    # then reject non-screenshot bodies over the PR 1 256 KiB limit after parse.
    del length
    return MAX_SCREENSHOT_JSON_BYTES


def _decode_screenshot_b64(raw: str) -> bytes:
    text = str(raw or "").strip()
    if text.startswith("data:") and "," in text:
        text = text.split(",", 1)[1]
    try:
        data = base64.b64decode(text, validate=False)
    except Exception as exc:
        raise MediaJobError("Invalid screenshot encoding.", error="bad_screenshot") from exc
    return data


def parse_import_payload(raw: bytes, content_type: str) -> dict:
    ctype = (content_type or "").lower()
    if "multipart/form-data" in ctype:
        return _parse_multipart(raw, content_type)
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MediaJobError("Invalid JSON.", error="bad_request") from exc
    if not isinstance(data, dict):
        raise MediaJobError("Invalid JSON.", error="bad_request")
    b64 = data.get("screenshot_base64") or data.get("image_base64") or data.get("screenshot")
    if isinstance(b64, str) and b64.strip() and not data.get("screenshot_bytes"):
        blob = _decode_screenshot_b64(b64)
        if len(blob) > MAX_SCREENSHOT_BYTES:
            raise MediaJobError("Screenshot is too large.", error="body_too_large", status=413)
        data = dict(data)
        data["screenshot_bytes"] = blob
        data["screenshot_mime"] = str(data.get("screenshot_mime") or data.get("mime") or "")
        data.pop("screenshot_base64", None)
        data.pop("image_base64", None)
        if isinstance(data.get("screenshot"), str):
            data.pop("screenshot", None)
    return data


def _parse_multipart(raw: bytes, content_type: str) -> dict:
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=HTTP).parsebytes(header + raw)
    payload: Dict[str, Any] = {}
    if not msg.is_multipart():
        raise MediaJobError("Invalid screenshot upload.", error="bad_screenshot")
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition") or ""
        filename = part.get_filename()
        body = part.get_payload(decode=True) or b""
        if filename or name in {"screenshot", "image", "file"}:
            if len(body) > MAX_SCREENSHOT_BYTES:
                raise MediaJobError("Screenshot is too large.", error="body_too_large", status=413)
            payload["screenshot_bytes"] = body
            payload["screenshot_mime"] = str(part.get_content_type() or "")
            continue
        try:
            payload[str(name)] = body.decode("utf-8")
        except UnicodeDecodeError:
            payload[str(name)] = ""
    return payload


def read_import_http_body(handler) -> dict:
    headers = getattr(handler, "headers", {}) or {}
    length = parse_content_length(headers)
    ctype = _header(headers, "Content-Type")
    limit = import_body_limit(ctype, length)
    raw = read_bounded_stream(handler.rfile, length, limit)
    if length is None and not raw:
        return {}
    payload = parse_import_payload(raw, ctype)
    screenshot = payload.get("screenshot_bytes")
    if not (isinstance(screenshot, (bytes, bytearray)) and screenshot) and len(raw) > 256 * 1024:
        raise MediaJobError("Request body too large.", error="body_too_large", status=413)
    return payload
