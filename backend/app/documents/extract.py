"""M29 text and metadata extraction, all local.

- PDF: embedded text (pypdf); pages without text are OCRed when Tesseract is available
  (pages rendered with pdftoppm).
- Images: OCR (Tesseract); EXIF date, camera and GPS position.
- DOCX: paragraphs and core properties; XLSX: cell text; plain text formats: decoded.
OCR uses the installed Tesseract language data for English and Tamil. When the binary or
the data is missing, the result says so — nothing is guessed.
"""

import io
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

MAX_TEXT = 2_000_000
TEXT_EXT = {".txt", ".csv", ".md", ".json", ".geojson", ".kml", ".xml", ".html", ".htm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


@lru_cache
def ocr_languages() -> tuple[str, ...]:
    exe = shutil.which("tesseract")
    if not exe:
        return ()
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True,
                             timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    langs = {ln.strip() for ln in out.splitlines()[1:]}
    return tuple(x for x in ("eng", "tam") if x in langs)


def ocr_status() -> dict[str, Any]:
    langs = ocr_languages()
    if not shutil.which("tesseract"):
        return {"available": False, "reason": "Tesseract is not installed"}
    if not langs:
        return {"available": False, "reason": "Tesseract has no English or Tamil language "
                                              "data (install tesseract-ocr-eng / -tam)"}
    return {"available": True, "engine": "tesseract", "languages": list(langs)}


def _ocr_image(path: Path) -> str:
    langs = "+".join(ocr_languages())
    r = subprocess.run(["tesseract", str(path), "stdout", "-l", langs], capture_output=True,
                       text=True, timeout=300)
    return r.stdout


def _ocr_pdf(path: Path, pages: list[int]) -> dict[int, str]:
    out = {}
    if not shutil.which("pdftoppm"):
        return out
    with tempfile.TemporaryDirectory() as tmp:
        for n in pages[:50]:
            base = Path(tmp) / f"p{n}"
            subprocess.run(["pdftoppm", "-r", "200", "-gray", "-png", "-f", str(n + 1),
                            "-l", str(n + 1), "-singlefile", str(path), str(base)],
                           capture_output=True, timeout=120)
            img = base.with_suffix(".png")
            if img.exists():
                out[n] = _ocr_image(img)
    return out


def _gps(exif: dict) -> dict | None:
    gps = exif.get(34853)
    if not gps:
        return None

    def deg(v, ref):
        d, m, s = (float(x) for x in v)
        x = d + m / 60 + s / 3600
        return -x if ref in ("S", "W") else x
    try:
        return {"lat": round(deg(gps[2], gps[1]), 6), "lon": round(deg(gps[4], gps[3]), 6),
                "source": "image EXIF (device-reported, unverified)"}
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


def extract(path: Path, file_name: str, want_ocr: bool = True) -> dict[str, Any]:
    ext = Path(file_name).suffix.lower()
    meta: dict[str, Any] = {"extension": ext}
    text, method, info = "", "none", {}
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            rd = PdfReader(str(path))
            m = rd.metadata or {}
            meta.update({"pages": len(rd.pages),
                         **{k.strip("/").lower(): str(v) for k, v in m.items()
                            if k in ("/Title", "/Author", "/Subject", "/Creator", "/Producer",
                                     "/CreationDate", "/ModDate")}})
            pages = [(p.extract_text() or "") for p in rd.pages]
            method = "embedded"
            empty = [i for i, t in enumerate(pages) if len(t.strip()) < 20]
            if empty and want_ocr and ocr_status()["available"]:
                for i, t in _ocr_pdf(path, empty).items():
                    pages[i] = t
                method = "embedded+ocr" if len(empty) < len(pages) else "ocr"
                info["ocr_pages"] = [i + 1 for i in empty[:50]]
            elif empty:
                info["pages_without_text"] = [i + 1 for i in empty]
            text = "\n".join(pages)
        elif ext in IMAGE_EXT:
            from PIL import Image
            with Image.open(path) as im:
                meta.update({"width": im.width, "height": im.height, "format": im.format})
                ex = im.getexif()
                if ex:
                    meta.update({k: str(ex.get(t)) for k, t in (("datetime", 306),
                                                                ("camera_make", 271),
                                                                ("camera_model", 272))
                                 if ex.get(t)})
                    g = _gps({34853: ex.get_ifd(34853)} if ex.get_ifd(34853) else {})
                    if g:
                        meta["gps"] = g
            if want_ocr and ocr_status()["available"]:
                text, method = _ocr_image(path), "ocr"
        elif ext == ".docx":
            import docx
            d = docx.Document(str(path))
            cp = d.core_properties
            meta.update({k: str(v) for k, v in (("title", cp.title), ("author", cp.author),
                                                ("created", cp.created),
                                                ("modified", cp.modified)) if v})
            text = "\n".join(p.text for p in d.paragraphs)
            text += "\n" + "\n".join(c.text for t in d.tables for r in t.rows for c in r.cells)
            method = "embedded"
        elif ext == ".xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(path, read_only=True, data_only=True)
            meta["sheets"] = wb.sheetnames
            buf = io.StringIO()
            for ws in wb.worksheets[:10]:
                for row in ws.iter_rows(values_only=True, max_row=5000):
                    buf.write(" ".join(str(c) for c in row if c is not None) + "\n")
            text, method = buf.getvalue(), "embedded"
        elif ext in TEXT_EXT:
            text, method = path.read_bytes()[:MAX_TEXT].decode("utf-8", "replace"), "embedded"
    except Exception as e:  # noqa: BLE001 - a damaged file must still be stored
        info["error"] = f"{type(e).__name__}: {e}"[:300]
    info["ocr"] = ocr_status() if method in ("ocr", "embedded+ocr") or ext in IMAGE_EXT \
        else {"used": False}
    return {"text": text[:MAX_TEXT], "text_method": method, "metadata": meta,
            "extraction": info}
