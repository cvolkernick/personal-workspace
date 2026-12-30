"""Video and screenshot recipe import. Fixtures only — no network, no real binaries."""

from __future__ import annotations

import io
import json
import os
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rt_dashboard.recipe_import import (
    BLOCKED_MESSAGE,
    MemoryImportStore,
    RecipeImportError,
    build_preview,
    read_preview_request,
)
from rt_dashboard.recipe_import_media import (
    DEFAULT_FRAMES,
    MAX_DOWNLOAD_BYTES,
    MAX_DURATION_S,
    MAX_FRAMES,
    MAX_MEDIA_WALL_S,
    MAX_SCREENSHOT_BYTES,
    TOOLS_MISSING_MESSAGE,
    JobClock,
    extract_video_recipe,
    is_video_url,
    read_bounded_stream,
    read_import_http_body,
)

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures"
PLAIN = (FIX / "recipe_import_plain.txt").read_text(encoding="utf-8")
CAPTION_VTT = (FIX / "recipe_import_caption.vtt").read_text(encoding="utf-8")
VIDEO_URL = "https://www.youtube.com/watch?v=recipefixture"
TIKTOK_URL = "https://www.tiktok.com/@cook/video/123"
REEL_URL = "https://www.instagram.com/reel/abc123/"

TARGETS = {
    "payload": {
        "calories": 2100.0,
        "protein_g": 210.0,
        "carbs_g": 180.0,
        "fat_g": 55.0,
        "fiber_g": 35.0,
        "sugar_g": 50.0,
    },
    "updated_at": "2026-12-30T00:00:00Z",
    "source": "turso",
}
CHICKEN = {
    "id": "chicken-breast",
    "name": "chicken breast",
    "serving_g": 100,
    "calories": 165,
    "protein_g": 31,
    "carbs_g": 0,
    "fat_g": 3.6,
    "fiber_g": 0,
    "sugar_g": 0,
    "qty": 5,
    "unit": None,
}
RICE = {
    "id": "brown-rice",
    "name": "brown rice",
    "serving_g": 100,
    "calories": 123,
    "protein_g": 2.7,
    "carbs_g": 25.6,
    "fat_g": 1.0,
    "fiber_g": 1.6,
    "sugar_g": 0.2,
    "qty": 400,
    "unit": "g",
}
OIL = {
    "id": "olive-oil",
    "name": "olive oil",
    "serving_g": 100,
    "calories": 884,
    "protein_g": 0,
    "carbs_g": 0,
    "fat_g": 100,
    "fiber_g": 0,
    "sugar_g": 0,
}
TINY_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64 + b"\xff\xd9"
RECIPE_JSON = json.dumps(
    {
        "name": "Garlic Chicken Skillet",
        "yield_servings": 2,
        "ingredients": [
            "200 g chicken breast",
            "1 cup brown rice",
            "10 g olive oil",
        ],
        "instructions": [
            "Cook the chicken breast in olive oil.",
            "Serve over brown rice.",
        ],
    }
)


def _inv():
    return {"ingredients": [CHICKEN, RICE, OIL]}


def _public_dns(host, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]


def _lookup_all(name):
    if name in {"yt-dlp", "ffmpeg"}:
        return f"/mock/bin/{name}"
    return None


def _lookup_none(_name):
    return None


def _proc(argv, code=0, stdout=b"", stderr=b""):
    return subprocess.CompletedProcess(argv, code, stdout, stderr)


class _Handler:
    def __init__(self, body: bytes, headers: dict):
        self.rfile = io.BytesIO(body)
        self.headers = headers


def _preview(payload, **kwargs):
    store = kwargs.pop("store", None) or MemoryImportStore()
    with mock.patch("rt_dashboard.recipe_import.socket.getaddrinfo", side_effect=_public_dns):
        return build_preview(
            "chris",
            payload,
            inventory=_inv(),
            targets_record=TARGETS,
            store=store,
            usda_search=lambda name: None,
            nourish_foods=[],
            fetch=kwargs.pop("fetch", lambda url, timeout: (403, {}, b"nope", None)),
            **kwargs,
        )


class VideoUrlDetect(unittest.TestCase):
    def test_reels_tiktok_youtube(self):
        self.assertTrue(is_video_url(VIDEO_URL))
        self.assertTrue(is_video_url(TIKTOK_URL))
        self.assertTrue(is_video_url(REEL_URL))
        self.assertTrue(is_video_url("https://youtu.be/abc"))
        self.assertFalse(is_video_url("https://example.com/chicken-rice"))


class CaptionTranscriptFrames(unittest.TestCase):
    def test_caption_path_skips_transcript_and_frames(self):
        calls = []

        def runner(argv, timeout, cwd):
            calls.append(list(argv))
            self.assertNotIn("whisper", " ".join(argv).lower())
            if "--dump-json" in argv:
                info = {
                    "title": "Garlic Chicken Skillet",
                    "description": PLAIN,
                    "duration": 42,
                }
                return _proc(argv, stdout=json.dumps(info).encode("utf-8"))
            if "--write-subs" in argv:
                Path(cwd, "subs.en.vtt").write_text(CAPTION_VTT, encoding="utf-8")
                return _proc(argv)
            raise AssertionError(f"expensive step ran: {argv}")

        def boom_transcribe(_path):
            raise AssertionError("transcription should not run")

        def boom_vision(*_a, **_k):
            raise AssertionError("vision should not run")

        out = _preview(
            {"url": VIDEO_URL, "slot": "dinner"},
            media_runner=runner,
            media_lookup=_lookup_all,
            transcribe=boom_transcribe,
            vision_chat=boom_vision,
            chat=boom_vision,
        )
        preview = out["preview"]
        self.assertEqual(preview["extraction_stage"], "caption")
        self.assertEqual(preview["name"], "Garlic Chicken Skillet")
        self.assertFalse(preview["wrote_recipe"])
        self.assertFalse(preview["wrote_food_log"])
        self.assertFalse(preview["wrote_stock"])
        chicken = next(ln for ln in preview["ingredients"] if "chicken" in ln["name"])
        self.assertEqual(chicken["pantry"]["status"], "check")
        joined = [" ".join(c) for c in calls]
        self.assertTrue(any("--dump-json" in c for c in joined))
        self.assertFalse(any("bestaudio" in c or "worst" in c for c in joined))
        self.assertFalse(any(c[0].endswith("ffmpeg") for c in calls))

    def test_transcript_path_after_incomplete_captions(self):
        calls = []

        def runner(argv, timeout, cwd):
            calls.append(list(argv))
            if "--dump-json" in argv:
                info = {"title": "reel", "description": "link in bio", "duration": 30}
                return _proc(argv, stdout=json.dumps(info).encode("utf-8"))
            if "--write-subs" in argv:
                return _proc(argv)
            if "bestaudio" in " ".join(argv):
                Path(cwd, "audio.mp3").write_bytes(b"ID3fakeaudio")
                return _proc(argv)
            raise AssertionError(f"frames should not run: {argv}")

        def chat(messages, **_k):
            content = messages[0]["content"]
            if isinstance(content, list):
                raise AssertionError("vision should not run")
            text = str(content)
            if "chicken breast" in text.lower():
                return {"answer": RECIPE_JSON}
            return {"answer": "not a recipe"}

        out = _preview(
            {"url": TIKTOK_URL},
            media_runner=runner,
            media_lookup=_lookup_all,
            transcribe=lambda path: PLAIN,
            chat=chat,
            vision_chat=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("vision")),
        )
        self.assertEqual(out["preview"]["extraction_stage"], "transcript")
        self.assertTrue(any("bestaudio" in " ".join(c) for c in calls))
        self.assertFalse(any(c[0].endswith("ffmpeg") for c in calls))

    def test_frames_path_is_last_resort(self):
        calls = []
        vision_calls = []

        def runner(argv, timeout, cwd):
            calls.append(list(argv))
            if "--dump-json" in argv:
                info = {"title": "reel", "description": "watch till the end", "duration": 24}
                return _proc(argv, stdout=json.dumps(info).encode("utf-8"))
            if "--write-subs" in argv:
                return _proc(argv)
            if "bestaudio" in " ".join(argv):
                Path(cwd, "audio.m4a").write_bytes(b"fake")
                return _proc(argv)
            if "worst" in " ".join(argv):
                Path(cwd, "video.mp4").write_bytes(b"fakevideo")
                return _proc(argv)
            if argv[0].endswith("ffmpeg"):
                n = int(argv[argv.index("-frames:v") + 1])
                self.assertGreaterEqual(n, 4)
                self.assertLessEqual(n, MAX_FRAMES)
                for i in range(1, n + 1):
                    Path(cwd, f"frame_{i:02d}.jpg").write_bytes(TINY_JPEG)
                return _proc(argv)
            raise AssertionError(argv)

        def vision(messages, **_k):
            vision_calls.append(messages)
            content = messages[0]["content"]
            self.assertIsInstance(content, list)
            images = [p for p in content if p.get("type") == "image_url"]
            self.assertGreaterEqual(len(images), 4)
            self.assertLessEqual(len(images), 6)
            return {"answer": RECIPE_JSON}

        def chat(messages, **_k):
            content = messages[0]["content"]
            if isinstance(content, list):
                return vision(messages)
            return {"answer": "not a recipe"}

        out = _preview(
            {"url": REEL_URL},
            media_runner=runner,
            media_lookup=_lookup_all,
            transcribe=lambda path: "um yeah cook the stuff",
            chat=chat,
            vision_chat=vision,
        )
        self.assertEqual(out["preview"]["extraction_stage"], "frames")
        self.assertEqual(len(vision_calls), 1)
        self.assertTrue(any(c[0].endswith("ffmpeg") for c in calls))

    def test_transcription_unavailable_falls_back_to_captions(self):
        def runner(argv, timeout, cwd):
            if "--dump-json" in argv:
                info = {"title": "Garlic Chicken Skillet", "description": "", "duration": 40}
                return _proc(argv, stdout=json.dumps(info).encode("utf-8"))
            if "--write-subs" in argv:
                Path(cwd, "subs.en.vtt").write_text(CAPTION_VTT, encoding="utf-8")
                return _proc(argv)
            raise AssertionError(f"should stay on captions: {argv}")

        with mock.patch(
            "rt_dashboard.recipe_import_media.transcription_credentials",
            return_value={"provider": "", "token": "", "source": "none"},
        ):
            out = _preview(
                {"url": VIDEO_URL},
                media_runner=runner,
                media_lookup=_lookup_all,
                chat=lambda *_a, **_k: {"answer": "not a recipe"},
            )
        self.assertEqual(out["preview"]["extraction_stage"], "caption")
        self.assertEqual(out["preview"]["name"], "Garlic Chicken Skillet")


class CapsCleanupAndDegrade(unittest.TestCase):
    def test_duration_cap(self):
        def runner(argv, timeout, cwd):
            if "--dump-json" in argv:
                info = {"title": "long", "description": PLAIN, "duration": MAX_DURATION_S + 5}
                return _proc(argv, stdout=json.dumps(info).encode("utf-8"))
            raise AssertionError("download should not start")

        with self.assertRaises(RecipeImportError) as ctx:
            _preview(
                {"url": VIDEO_URL},
                media_runner=runner,
                media_lookup=_lookup_all,
            )
        self.assertEqual(ctx.exception.error, "media_too_long")

    def test_download_size_cap(self):
        def runner(argv, timeout, cwd):
            if "--dump-json" in argv:
                info = {"title": "reel", "description": "no recipe here", "duration": 20}
                return _proc(argv, stdout=json.dumps(info).encode("utf-8"))
            if "--write-subs" in argv:
                return _proc(argv)
            if "bestaudio" in " ".join(argv):
                Path(cwd, "audio.mp3").write_bytes(b"x" * 64)
                return _proc(argv)
            raise AssertionError(argv)

        with mock.patch("rt_dashboard.recipe_import_media.MAX_DOWNLOAD_BYTES", 16):
            with self.assertRaises(RecipeImportError) as ctx:
                _preview(
                    {"url": VIDEO_URL},
                    media_runner=runner,
                    media_lookup=_lookup_all,
                    transcribe=lambda path: PLAIN,
                    chat=lambda *_a, **_k: {"answer": "nope"},
                )
        self.assertEqual(ctx.exception.error, "media_too_large")

    def test_wall_time_cap(self):
        clock = JobClock(wall_s=0.0, now=lambda: 10.0)
        with self.assertRaises(Exception) as ctx:
            extract_video_recipe(
                VIDEO_URL,
                lookup=_lookup_all,
                runner=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("no cmd")),
                clock=clock,
            )
        self.assertEqual(getattr(ctx.exception, "error", ""), "media_timeout")
        self.assertEqual(MAX_MEDIA_WALL_S, 50.0)

    def test_frame_count_capped_at_six(self):
        seen = {}

        def runner(argv, timeout, cwd):
            if "--dump-json" in argv:
                return _proc(
                    argv,
                    stdout=json.dumps({"title": "x", "description": "x", "duration": 12}).encode(),
                )
            if "--write-subs" in argv:
                return _proc(argv)
            if "bestaudio" in " ".join(argv):
                Path(cwd, "audio.mp3").write_bytes(b"a")
                return _proc(argv)
            if "worst" in " ".join(argv):
                Path(cwd, "video.mp4").write_bytes(b"v")
                return _proc(argv)
            if argv[0].endswith("ffmpeg"):
                seen["frames"] = int(argv[argv.index("-frames:v") + 1])
                for i in range(1, seen["frames"] + 1):
                    Path(cwd, f"frame_{i:02d}.jpg").write_bytes(TINY_JPEG)
                return _proc(argv)
            raise AssertionError(argv)

        parsed, stage, raw = extract_video_recipe(
            VIDEO_URL,
            lookup=_lookup_all,
            runner=runner,
            transcribe=lambda path: "nope",
            chat=lambda *_a, **_k: {"answer": "nope"},
            vision_chat=lambda *_a, **_k: {"answer": RECIPE_JSON},
            frame_count=99,
        )
        self.assertEqual(stage, "frames")
        self.assertEqual(seen["frames"], MAX_FRAMES)
        self.assertEqual(parsed["name"], "Garlic Chicken Skillet")
        self.assertEqual(DEFAULT_FRAMES, 5)
        del raw

    def test_temp_cleanup_on_failure(self):
        held = {}

        def runner(argv, timeout, cwd):
            held["cwd"] = cwd
            self.assertTrue(os.path.isdir(cwd))
            if "--dump-json" in argv:
                return _proc(argv, code=1, stderr=b"blocked")
            raise AssertionError(argv)

        before = set(os.listdir(tempfile.gettempdir()))
        with self.assertRaises(RecipeImportError) as ctx:
            _preview(
                {"url": VIDEO_URL},
                media_runner=runner,
                media_lookup=_lookup_all,
            )
        self.assertEqual(ctx.exception.error, "blocked_link")
        self.assertIn("Paste the recipe text or a screenshot", ctx.exception.message)
        self.assertFalse(os.path.isdir(held["cwd"]))
        after = set(os.listdir(tempfile.gettempdir()))
        leftover = [n for n in after - before if n.startswith("fitdash-recipe-")]
        self.assertEqual(leftover, [])

    def test_missing_binaries_degrade_with_clear_error(self):
        with self.assertRaises(RecipeImportError) as ctx:
            _preview(
                {"url": VIDEO_URL},
                media_lookup=_lookup_none,
                media_runner=lambda *_a, **_k: (_ for _ in ()).throw(
                    AssertionError("must not spawn missing binaries")
                ),
            )
        self.assertEqual(ctx.exception.error, "media_tools_missing")
        self.assertEqual(ctx.exception.message, TOOLS_MISSING_MESSAGE)
        self.assertIn("Paste the recipe text or a screenshot", ctx.exception.message)

    def test_blocked_link_matches_pr1_message(self):
        def runner(argv, timeout, cwd):
            return _proc(argv, code=1, stderr=b"Private video")

        with self.assertRaises(RecipeImportError) as ctx:
            _preview(
                {"url": VIDEO_URL},
                media_runner=runner,
                media_lookup=_lookup_all,
            )
        self.assertEqual(ctx.exception.error, "blocked_link")
        self.assertEqual(ctx.exception.message, BLOCKED_MESSAGE)

    def test_no_local_whisper_in_media_module(self):
        src = (ROOT / "rt_dashboard" / "recipe_import_media.py").read_text(encoding="utf-8")
        self.assertNotIn("whisper.cpp", src)
        self.assertNotIn("openai-whisper", src)
        self.assertNotIn("WHISPER_", src)
        self.assertNotIn('which("whisper")', src)
        self.assertNotIn("apt install", src)
        self.assertNotIn("pip install", src)
        self.assertIn("No local whisper", src)


class ScreenshotAndUpload(unittest.TestCase):
    def test_screenshot_vision_parse_then_fit(self):
        vision_calls = []

        def vision(messages, **_k):
            vision_calls.append(messages)
            content = messages[0]["content"]
            self.assertTrue(any(p.get("type") == "image_url" for p in content))
            return {"answer": RECIPE_JSON}

        out = _preview(
            {"screenshot_bytes": TINY_JPEG, "screenshot_mime": "image/jpeg", "slot": "lunch"},
            vision_chat=vision,
            chat=vision,
        )
        preview = out["preview"]
        self.assertEqual(preview["extraction_stage"], "screenshot")
        self.assertEqual(len(vision_calls), 1)
        self.assertEqual(preview["targets"]["slot"], "lunch")
        self.assertFalse(preview["wrote_recipe"])
        self.assertIsNotNone(preview["macros_per_serving"]["calories"])
        chicken = next(ln for ln in preview["ingredients"] if "chicken" in ln["name"])
        self.assertEqual(chicken["pantry"]["status"], "check")

    def test_oversized_upload_rejected_without_whole_body_read(self):
        class CountingIO(io.BytesIO):
            def __init__(self, data):
                super().__init__(data)
                self.read_bytes = 0

            def read(self, n=-1):
                chunk = super().read(n)
                self.read_bytes += len(chunk)
                return chunk

        huge = b"x" * (MAX_SCREENSHOT_BYTES + 80_000)
        handler = _Handler(
            huge,
            {
                "Content-Length": str(len(huge)),
                "Content-Type": "multipart/form-data; boundary=abc",
            },
        )
        handler.rfile = CountingIO(huge)
        with self.assertRaises(RecipeImportError) as ctx:
            read_preview_request(handler)
        self.assertEqual(ctx.exception.error, "body_too_large")
        self.assertEqual(ctx.exception.status, 413)
        self.assertEqual(handler.rfile.read_bytes, 0)

        with self.assertRaises(Exception) as ctx2:
            read_bounded_stream(io.BytesIO(b"abcdef"), 6, 3)
        self.assertEqual(ctx2.exception.error, "body_too_large")

    def test_streaming_json_and_multipart_screenshot(self):
        body = json.dumps({"text": PLAIN, "slot": "dinner"}).encode("utf-8")
        handler = _Handler(
            body,
            {"Content-Length": str(len(body)), "Content-Type": "application/json"},
        )
        payload = read_import_http_body(handler)
        self.assertEqual(payload["text"], PLAIN)

        boundary = "----Bound"
        parts = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="slot"\r\n\r\n'
            "dinner\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="screenshot"; filename="shot.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n"
        ).encode("utf-8") + TINY_JPEG + f"\r\n--{boundary}--\r\n".encode("utf-8")
        handler = _Handler(
            parts,
            {
                "Content-Length": str(len(parts)),
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
        )
        payload = read_import_http_body(handler)
        self.assertEqual(payload["screenshot_bytes"], TINY_JPEG)
        self.assertEqual(payload["slot"], "dinner")

    def test_preview_source_does_not_call_read_json_for_screenshots(self):
        server = (ROOT / "server.py").read_text(encoding="utf-8")
        self.assertIn("read_preview_request", server)
        dash = (ROOT / "api" / "dashboard.py").read_text(encoding="utf-8")
        self.assertIn("read_preview_request", dash)
        media = (ROOT / "rt_dashboard" / "recipe_import_media.py").read_text(encoding="utf-8")
        self.assertIn("read_bounded_stream", media)
        self.assertNotIn("openai-whisper", media)


class BindingRulesStillHold(unittest.TestCase):
    def test_targets_unavailable_on_video_preview(self):
        store = MemoryImportStore()
        with mock.patch("rt_dashboard.recipe_import.socket.getaddrinfo", side_effect=_public_dns):
            with self.assertRaises(RecipeImportError) as ctx:
                build_preview(
                    "chris",
                    {"url": VIDEO_URL},
                    inventory=_inv(),
                    targets_record={"payload": {}, "source": "file"},
                    store=store,
                    media_lookup=_lookup_all,
                    nourish_foods=[],
                )
        self.assertEqual(ctx.exception.error, "targets_unavailable")
        self.assertEqual(store.rows, {})

    def test_download_cap_constant(self):
        self.assertEqual(MAX_DOWNLOAD_BYTES, 25 * 1024 * 1024)
        self.assertEqual(MAX_FRAMES, 6)


if __name__ == "__main__":
    unittest.main()
