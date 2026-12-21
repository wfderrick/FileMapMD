"""Short-lived PDF process. Read a single checked handle, never a supplied path."""
import json
import sys

from pdf_extract import ExtractionError, extract

MAX_BYTES = 128 * 1024 * 1024


def probe():
    try:
        import pypdfium2
    except (ImportError, OSError):
        return {"pdf": False, "ocr": ""}
    try:
        from PIL import Image
        import ocr_engine
        provider = ocr_engine.available()
    except (ImportError, OSError):
        provider = ""
    return {"pdf": True, "ocr": provider}


def main():
    command = sys.argv[1]
    if command == "sample":
        from pdf_sample import build_sample_pdf
        sys.stdout.buffer.write(build_sample_pdf())
        return
    try:
        if command == "probe":
            result = probe()
        else:
            data = sys.stdin.buffer.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise ExtractionError("PDF exceeds the 128 MiB limit.")
            result = extract(data, mode=command)
    except ExtractionError as exc:
        result = {"error": str(exc)}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=True).encode("ascii"))


if __name__ == "__main__":
    main()
