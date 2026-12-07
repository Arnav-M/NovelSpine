#!/usr/bin/env python3
"""Capture Microsoft Store screenshots and blur personal name fragments."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "src-tauri" / "msix" / "store-listing" / "screenshots"
DEMO_ROOT = Path(r"C:\NovelSpine-Demo")
API = "http://127.0.0.1:8765"
UI = "http://localhost:5174"
VIEWPORT = (1920, 1080)

BLUR_PATTERNS = re.compile(r"arnav[\s\-_]*m?", re.IGNORECASE)


def log(msg: str) -> None:
    print(msg, flush=True)


def wait_for_api(timeout: float = 120.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if requests.get(f"{API}/health", timeout=2).ok:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise RuntimeError("API did not become ready in time. Run: npm run start")


def ffmpeg_path() -> str | None:
    bundled = ROOT / "src-tauri" / "resources" / "ffmpeg" / "ffmpeg.exe"
    if bundled.is_file():
        return str(bundled)
    found = shutil.which("ffmpeg")
    return found


def set_project_folder() -> None:
    requests.put(
        f"{API}/prefs",
        json={"data": {"project_folder": str(DEMO_ROOT)}},
        timeout=10,
    )


def apply_default_prefs() -> None:
    requests.put(
        f"{API}/prefs",
        json={
            "data": {
                "project_folder": str(DEMO_ROOT),
                "default_voice": "en-US-AriaNeural",
                "default_engine": "edge",
                "default_audio_format": "m4b",
            }
        },
        timeout=10,
    )


def setup_demo_assets() -> dict[str, Path]:
    """Stage sample content under a path that does not include the username."""
    book_dir = DEMO_ROOT / "The Mozart Conspiracy"
    player_dir = DEMO_ROOT / "Doomsday Prophecy"
    book_dir.mkdir(parents=True, exist_ok=True)
    player_dir.mkdir(parents=True, exist_ok=True)

    fixtures = ROOT / "tests" / "fixtures" / "pdfs"
    pdf_src = fixtures / "the-mozart-conspiracy.pdf"
    md_src = fixtures / "doomsday-prophecy.readable.md"
    cover_src = fixtures / "doomsday-prophecy.readable.cover.png"

    pdf = book_dir / "the-mozart-conspiracy.pdf"
    md = player_dir / "doomsday-prophecy.readable.md"
    cover = player_dir / "doomsday-prophecy.readable.cover.png"
    audio = player_dir / "doomsday-prophecy.audiobook.mp3"
    chapters = player_dir / "doomsday-prophecy.audiobook.chapters.json"

    shutil.copy2(pdf_src, pdf)
    shutil.copy2(md_src, md)
    shutil.copy2(cover_src, cover)

    ffmpeg = ffmpeg_path()
    if ffmpeg and (not audio.is_file() or audio.stat().st_size < 1000):
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:duration=180",
                "-c:a",
                "libmp3lame",
                "-q:a",
                "6",
                str(audio),
            ],
            check=True,
            capture_output=True,
        )

    if not chapters.is_file():
        chapters.write_text(
            json.dumps(
                [
                    {"id": "1", "title": "Chapter One", "start_ms": 0, "end_ms": 60000, "file": str(audio)},
                    {"id": "2", "title": "Chapter Two", "start_ms": 60000, "end_ms": 120000, "file": str(audio)},
                    {"id": "3", "title": "Chapter Three", "start_ms": 120000, "end_ms": 180000, "file": str(audio)},
                ],
                indent=2,
            ),
            encoding="utf-8",
        )

    apply_default_prefs()

    return {
        "pdf": pdf,
        "md": md,
        "audio": audio,
        "demo_root": DEMO_ROOT,
    }


def apply_default_prefs() -> None:
    requests.put(
        f"{API}/prefs",
        json={
            "project_folder": str(DEMO_ROOT),
            "default_voice": "en-US-AriaNeural",
            "default_engine": "edge",
            "default_audio_format": "m4b",
        },
        timeout=10,
    )


def blur_sensitive_text(path: Path) -> None:
    try:
        import easyocr
    except ImportError:
        log(f"  skip blur (easyocr missing): {path.name}")
        return

    reader = getattr(blur_sensitive_text, "_reader", None)
    if reader is None:
        reader = easyocr.Reader(["en"], gpu=False, verbose=False)
        blur_sensitive_text._reader = reader

    img = Image.open(path).convert("RGB")
    results = reader.readtext(str(path), detail=1, paragraph=False)
    blurred = img.copy()
    w, h = blurred.size
    for bbox, text, _conf in results:
        if not BLUR_PATTERNS.search(text):
            continue
        xs = [int(p[0]) for p in bbox]
        ys = [int(p[1]) for p in bbox]
        x0 = max(0, min(xs) - 12)
        y0 = max(0, min(ys) - 8)
        x1 = min(w, max(xs) + 12)
        y1 = min(h, max(ys) + 8)
        region = blurred.crop((x0, y0, x1, y1))
        blurred.paste(region.filter(ImageFilter.GaussianBlur(radius=14)), (x0, y0))
        log(f"  blurred: {text!r} in {path.name}")

    blurred.save(path, quality=95)


def enable_privacy_css(page) -> None:
    """Hide local file paths in screenshots (may contain the Windows username)."""
    page.add_style_tag(
        content="""
        #doc-library-folder,
        .file-chip span,
        #ab-source,
        .player-library-header-name {
          filter: blur(12px) !important;
        }
        """
    )


def capture() -> list[Path]:
    from playwright.sync_api import sync_playwright

    assets = setup_demo_assets()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    shots: list[Path] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            viewport={"width": VIEWPORT[0], "height": VIEWPORT[1]},
            device_scale_factor=1,
        )
        page = context.new_page()
        page.goto(UI, wait_until="networkidle", timeout=120_000)
        page.wait_for_selector(".app-header", timeout=60_000)
        page.reload(wait_until="networkidle")
        page.wait_for_selector(".app-header", timeout=60_000)
        enable_privacy_css(page)

        def snap(name: str) -> Path:
            path = OUT_DIR / name
            page.wait_for_timeout(400)
            page.screenshot(path=str(path), type="png")
            shots.append(path)
            log(f"Captured {path.name}")
            return path

        snap("01-convert-welcome.png")

        page.locator('input[type="file"]').set_input_files(str(assets["pdf"]))
        page.wait_for_selector(".file-chip strong", timeout=30_000)
        snap("02-convert-pdf-selected.png")

        page.locator('input[type="file"]').set_input_files(str(assets["md"]))
        page.wait_for_selector("text=Markdown loaded", timeout=30_000)
        snap("03-convert-markdown-ready.png")

        page.get_by_role("button", name="Create audiobook").click()
        page.wait_for_selector("#audiobook-settings-title, h2:has-text('Audiobook')", timeout=15_000)
        snap("04-audiobook-settings.png")
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)

        apply_default_prefs()
        page.reload(wait_until="networkidle")
        page.wait_for_selector(".app-header", timeout=60_000)
        enable_privacy_css(page)
        page.get_by_role("tab", name="Player").click()
        page.wait_for_selector("#player-audiobook-select", timeout=30_000)
        page.wait_for_timeout(800)
        page.select_option("#player-audiobook-select", label="doomsday-prophecy (mp3)")
        page.wait_for_timeout(2000)
        play_btn = page.locator(".player-stage button[aria-label='Play'], .player-stage .btn-play").first
        if play_btn.count():
            play_btn.click()
            page.wait_for_timeout(800)
        snap("05-player.png")

        page.get_by_role("button", name="Settings").click()
        page.wait_for_selector("#settings-title", timeout=10_000)
        snap("06-settings.png")

        browser.close()

    return shots


def main() -> int:
    wait_for_api()
    paths = capture()
    log("Blurring personal names…")
    for path in paths:
        blur_sensitive_text(path)
    log(f"Done — {len(paths)} screenshots in {OUT_DIR}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        log(f"ERROR: {exc}")
        raise SystemExit(1) from exc
