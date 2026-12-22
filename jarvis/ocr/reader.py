"""OCR mit Tesseract (kostenlos & lokal)."""
from __future__ import annotations

import os
import re
import shutil
from typing import List, Optional

from PIL import Image

from jarvis.utils.logger import log

TESSERACT_CANDIDATES = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    # Linux (Nobara/Fedora, CachyOS/Arch)
    "/usr/bin/tesseract",
    "/usr/local/bin/tesseract",
]

NOT_INSTALLED_MSG = (
    "Tesseract OCR ist nicht installiert. Windows: Installer von "
    "https://github.com/UB-Mannheim/tesseract/wiki (deutsche Sprachdaten "
    "mitwaehlen). Nobara/Fedora: sudo dnf install tesseract tesseract-langpack-deu. "
    "CachyOS/Arch: sudo pacman -S tesseract tesseract-data-deu."
)


class OCRError(Exception):
    pass


class OCRReader:
    def __init__(self, language: str = "deu+eng") -> None:
        self.language = language or "deu+eng"
        self._tesseract_path: Optional[str] = None
        self._initialized = False

    def _resolve_tesseract(self) -> Optional[str]:
        exe = shutil.which("tesseract")
        if exe:
            return exe
        for candidate in TESSERACT_CANDIDATES:
            if candidate and os.path.isfile(candidate):
                return candidate
        return None

    def available(self) -> bool:
        return self._resolve_tesseract() is not None

    def set_language(self, language: str) -> None:
        self.language = language or "deu+eng"

    def _resolve_language(self) -> str:
        import pytesseract

        wanted = [part for part in self.language.split("+") if part]
        try:
            installed = set(pytesseract.get_languages(config=""))
            usable = [lang for lang in wanted if lang in installed]
            if not usable and "eng" in installed:
                usable = ["eng"]
            if not usable:
                raise OCRError(
                    f"Keine der OCR-Sprachen ({self.language}) ist installiert. "
                    "In Tesseract mindestens 'English' installieren."
                )
            return "+".join(usable)
        except OCRError:
            raise
        except Exception as exc:
            log.warning("OCR-Sprachen konnten nicht geprueft werden: %s", exc)
            return self.language

    def read_image(self, image: Image.Image) -> str:
        """Fuehrt OCR auf einem PIL-Bild aus und gibt bereinigten Text zurueck."""
        try:
            import pytesseract
        except ImportError as exc:
            raise OCRError(
                "Das Python-Paket 'pytesseract' fehlt: pip install pytesseract"
            ) from exc

        if not self._initialized:
            path = self._resolve_tesseract()
            if not path:
                raise OCRError(NOT_INSTALLED_MSG)
            pytesseract.pytesseract.tesseract_cmd = path
            self._tesseract_path = path
            self._initialized = True

        if not image:
            raise OCRError("Kein Bild fuer die Texterkennung erhalten.")
        try:
            gray = image.convert("L")
            raw_text = pytesseract.image_to_string(gray, lang=self._resolve_language())
        except pytesseract.TesseractNotFoundError:  # type: ignore[attr-defined]
            self._initialized = False
            raise OCRError(NOT_INSTALLED_MSG) from None
        except OCRError:
            raise
        except Exception as exc:
            raise OCRError(f"Texterkennung fehlgeschlagen: {exc}") from exc

        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw_text.splitlines()]
        return "\n".join(line for line in lines if line).strip()
