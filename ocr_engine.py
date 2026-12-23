"""Local English OCR for the PDF worker. Page pixels never go to disk."""

import asyncio
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
import sys

from filemap_env import setting


class OCRError(RuntimeError):
    """A page could not be read. Messages are safe for the application log."""


class OCRUnavailable(OCRError):
    """No local English OCR provider is available."""


_PAGE_TIMEOUT = 20


def _tesseract(args, data, timeout):
    return subprocess.run(
        args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=timeout, shell=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env=dict(os.environ, OMP_THREAD_LIMIT="1", OMP_NUM_THREADS="1"),
    )


def _find_tesseract():
    executable = "tesseract.exe" if sys.platform == "win32" else "tesseract"
    for path in (setting("TESSERACT"), shutil.which(executable)):
        if not path or not Path(path).is_absolute():
            continue
        if sys.platform == "win32" and Path(path).suffix.lower() != ".exe":
            continue
        try:
            probe = _tesseract([path, "--list-langs"], b"", 5)
            if probe.returncode == 0 and b"eng" in probe.stdout.splitlines():
                return path
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
    return None


def _windows_reader():
    # Probe all three components before advertising a usable Windows reader.
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import Buffer

    for language in OcrEngine.available_recognizer_languages:
        if language.language_tag.split("-")[0].lower() == "en":
            engine = OcrEngine.try_create_from_language(language)
            if engine is not None:
                break
    else:
        return None

    async def read_page(image):
        size = image.width * image.height
        buffer = Buffer(size)
        buffer.length = size
        memoryview(buffer)[:] = image.tobytes()
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            buffer, BitmapPixelFormat.GRAY8, image.width, image.height
        )
        del buffer
        try:
            result = await asyncio.wait_for(engine.recognize_async(bitmap), _PAGE_TIMEOUT)
            return "\n".join(line.text for line in result.lines).strip()
        finally:
            bitmap.close()

    return read_page


@lru_cache(maxsize=1)
def _provider():
    # One probe per PDF worker, even for documents containing many scans.
    path = _find_tesseract()
    if path:
        return "Tesseract", path
    if sys.platform == "win32":
        try:
            reader = _windows_reader()
            if reader is not None:
                return "Windows OCR", reader
        except Exception:
            # Optional WinRT packages, the runtime or an OCR language may be absent.
            pass
    return "", None


def available() -> str:
    """Return the installed engine name, or an empty string."""
    return _provider()[0]


def _read_tesseract(path, image):
    png = BytesIO()
    image.save(png, format="PNG")
    result = _tesseract(
        [path, "stdin", "stdout", "-l", "eng"], png.getvalue(), _PAGE_TIMEOUT
    )
    if result.returncode:
        raise OCRError("Tesseract could not read this page.")
    return result.stdout.decode("utf-8", errors="replace").strip()


def recognize(image) -> str:
    """Recognize one PIL image in the synchronous PDF worker, preserving lines."""
    name, engine = _provider()
    if not name:
        raise OCRUnavailable("Local English OCR is unavailable.")
    try:
        if image.mode != "L":
            image = image.convert("L")
        if name == "Tesseract":
            return _read_tesseract(engine, image)
        return asyncio.run(engine(image))
    except OCRError:
        raise
    except (asyncio.TimeoutError, subprocess.TimeoutExpired):
        raise OCRError("Local OCR timed out.") from None
    except Exception:
        # Native exceptions and subprocess diagnostics can contain private paths.
        raise OCRError("Local OCR could not read this page.") from None
