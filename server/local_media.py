"""CPU-only speech processing for the local Brain."""

import io
import os
import subprocess
import threading
import wave
from functools import lru_cache
from pathlib import Path

from fastapi import HTTPException

speech_slot = threading.Lock()


@lru_cache(maxsize=1)
def speech_model():
    from faster_whisper import WhisperModel

    path = Path(os.getenv("THOTH_WHISPER_MODEL", "/models/whisper"))
    if not (path / "model.bin").is_file():
        raise HTTPException(503, "Install a local faster-whisper model")
    return WhisperModel(str(path), device="cpu", compute_type="int8", local_files_only=True)


def transcribe_segments(audio: bytes, *, maximum_seconds: int | None = None, preview: bool = False):
    import numpy as np

    # Pass a 16 kHz waveform to faster-whisper. This keeps audio decoding on the
    # same FFmpeg path as the desktop media routes, independent of PyAV's API.
    try:
        decoded = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-vn", "-t", str(maximum_seconds or 600), "-ac", "1", "-ar", "16000",
             "-f", "f32le", "pipe:1"],
            input=audio, capture_output=True, check=True, timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(422, "Could not decode audio") from None
    if not decoded:
        return []
    if not speech_slot.acquire(blocking=not preview):
        return []
    try:
        waveform = np.frombuffer(decoded, dtype="<f4")
        # A speculative preview must not queue behind committed recognition.
        options = dict(beam_size=1, best_of=1, temperature=0.0, condition_on_previous_text=False) if preview else {}
        segments, _ = speech_model().transcribe(waveform, vad_filter=True, **options)
        return [segment for segment in segments if segment.text.strip()]
    finally:
        speech_slot.release()


def synthesize(text: str, *, voice: str = 'en') -> bytes:
    try:
        result = subprocess.run(
            ["espeak-ng", "-v", voice, "--stdout", "--stdin"], input=text.encode(),
            capture_output=True, check=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(503, "Local speech synthesis is unavailable") from None
    # espeak-ng streams a placeholder length to stdout. Reframe the actual
    # PCM so clients can seek, play, and end each phrase at the right time.
    try:
        with wave.open(io.BytesIO(result.stdout), "rb") as source:
            pcm = source.readframes(len(result.stdout))
            if not pcm:
                raise wave.Error("empty synthesis")
            out = io.BytesIO()
            with wave.open(out, "wb") as dest:
                dest.setparams(source.getparams())
                dest.writeframes(pcm)
        return out.getvalue()
    except (EOFError, wave.Error, ValueError):
        raise HTTPException(503, "Invalid local speech audio") from None


def synthesize_mp3(text: str) -> bytes:
    wav = synthesize(text)
    try:
        return subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-f", "mp3", "pipe:1"],
            input=wav, capture_output=True, check=True, timeout=20,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(503, "Local MP3 encoding is unavailable") from None


def read_screen_text(image: bytes) -> str:
    from PIL import Image, UnidentifiedImageError

    try:
        with Image.open(io.BytesIO(image), formats=("PNG", "JPEG")) as frame:
            if frame.width * frame.height > 16_000_000:
                raise HTTPException(413, "Screenshot dimensions are too large")
            frame.thumbnail((2560, 1440))
            normalized = io.BytesIO()
            frame.convert("RGB").save(normalized, format="PNG")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError):
        raise HTTPException(422, "Could not decode screenshot") from None
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "eng"],
            input=normalized.getvalue(), capture_output=True, check=True, timeout=12,
        )
    except (OSError, subprocess.SubprocessError):
        raise HTTPException(503, "Local screen OCR is unavailable") from None
    return result.stdout.decode("utf-8", errors="replace").strip()[:20_000]
