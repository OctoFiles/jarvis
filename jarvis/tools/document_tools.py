"""Schritt 10: Dokumente lesen und kurz zusammenfassen (Tool ``read_document``).

Unterstuetzte Formate mit dem, was in der Umgebung vorhanden ist (keine neuen
Pakete):

* PDF: ``pdftotext`` (Poppler, Systemwerkzeug) oder ``pypdf``/``PyPDF2`` falls
  installiert.
* Word: ``.docx`` ueber ZIP + XML (Standardbibliothek), ``.doc`` ueber
  ``antiword`` falls vorhanden.
* Excel: ``.xlsx``/``.xlsm`` ueber ZIP + XML (Standardbibliothek). Altes
  ``.xls`` braucht ``xlrd`` (nicht installiert -> ehrliche Meldung).
* Text/CSV/Markdown als einfacher Fallback.

Alle Zugriffe nutzen das Safety-Gate ``file_tools.resolve_existing_path``
(nur erlaubte Ordner, keine Anmeldedateien). Die Funktion liefert Metadaten,
eine kurze extraktive Zusammenfassung und den Textauszug zum Weiterverarbeiten.
"""
from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from jarvis.tools import file_tools

DEFAULT_MAX_CHARS = 6000
MAX_CHARS_LIMIT = 12000
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_XML_BYTES = 20 * 1024 * 1024
MAX_SHEET_ROWS = 300

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _clean_text(text: str) -> str:
    text = str(text or "").replace("\x00", "").replace("\x0c", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _extract_pdf(path: Path) -> Tuple[Optional[str], str]:
    pdftotext = shutil.which("pdftotext")
    errors: List[str] = []
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", str(path), "-"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=20, check=False,
            )
            if proc.returncode == 0 and (proc.stdout or "").strip():
                return _clean_text(proc.stdout), ""
            detail = (proc.stderr or "").strip()[:200]
            errors.append(f"pdftotext: {detail or 'kein Text'}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"pdftotext: {exc}")
    for module_name in ("pypdf", "PyPDF2"):
        try:
            module = __import__(module_name)
            reader = module.PdfReader(str(path))
            pages = [(page.extract_text() or "") for page in reader.pages[:80]]
            text = _clean_text("\n\n".join(pages))
            if text:
                return text, ""
            errors.append(f"{module_name}: kein Text")
            break
        except ImportError:
            continue
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{module_name}: {exc}")
            break
    hint = ("PDF-Text braucht pdftotext (Poppler) oder pypdf. "
            "Vorschlag: Paket pypdf installieren oder pdftotext bereitstellen.")
    detail = "; ".join(errors)
    return None, (hint + (f" ({detail})" if detail else ""))


def _docx_paragraph_text(element: ET.Element) -> str:
    parts: List[str] = []
    for child in element.iter():
        tag = child.tag
        if tag == _W_NS + "t" and child.text:
            parts.append(child.text)
        elif tag == _W_NS + "tab":
            parts.append("\t")
        elif tag in (_W_NS + "br", _W_NS + "cr"):
            parts.append("\n")
    return "".join(parts)


def _extract_docx(path: Path) -> Tuple[Optional[str], str]:
    try:
        with zipfile.ZipFile(path) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_XML_BYTES:
                return None, "Word-Datei ist zu gross fuer die Textauslese."
            xml_bytes = archive.read(info)
    except KeyError:
        return None, "Kein Word-Dokumenttext (word/document.xml) in der Datei gefunden."
    except (zipfile.BadZipFile, OSError) as exc:
        return None, f"Word-Datei (.docx) konnte nicht geoeffnet werden: {exc}"
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        return None, f"Word-Inhalt konnte nicht gelesen werden: {exc}"
    paragraphs: List[str] = []
    for para in root.iter(_W_NS + "p"):
        line = _docx_paragraph_text(para)
        if line.strip():
            paragraphs.append(line)
    text = _clean_text("\n".join(paragraphs))
    if not text:
        return None, "Word-Dokument enthaelt keinen lesbaren Text."
    return text, ""


def _extract_doc(path: Path) -> Tuple[Optional[str], str]:
    antiword = shutil.which("antiword")
    if antiword:
        try:
            proc = subprocess.run(
                [antiword, str(path)], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15, check=False,
            )
            if proc.returncode == 0 and (proc.stdout or "").strip():
                return _clean_text(proc.stdout), ""
            detail = (proc.stderr or "").strip()[:200]
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)
    else:
        detail = "antiword nicht installiert"
    return None, ("Altes Word-Format (.doc) braucht antiword (Paket poppler-utils "
                  f"nicht noetig, Paket antiword). Detail: {detail}. "
                  "Vorschlag: als .docx speichern oder antiword installieren.")


def _read_shared_strings(archive: zipfile.ZipFile) -> List[str]:
    try:
        info = archive.getinfo("xl/sharedStrings.xml")
        if info.file_size > MAX_XML_BYTES:
            return []
        root = ET.fromstring(archive.read(info))
    except (KeyError, ET.ParseError, OSError, zipfile.BadZipFile):
        return []
    strings: List[str] = []
    for item in root.iter(_S_NS + "si"):
        strings.append("".join(t.text or "" for t in item.iter(_S_NS + "t")))
    return strings


def _sheet_names(archive: zipfile.ZipFile) -> Dict[str, str]:
    """Liefert rId -> Sheet-Name aus xl/workbook.xml."""
    mapping: Dict[str, str] = {}
    try:
        root = ET.fromstring(archive.read("xl/workbook.xml"))
    except (KeyError, ET.ParseError, OSError):
        return mapping
    for sheet in root.iter(_S_NS + "sheet"):
        rid = sheet.attrib.get(_R_NS + "id", "")
        name = sheet.attrib.get("name", "")
        if rid and name:
            mapping[rid] = name
    return mapping


def _sheet_targets(archive: zipfile.ZipFile) -> Dict[str, str]:
    """Liefert rId -> ZIP-Pfad der Worksheet-XML."""
    targets: Dict[str, str] = {}
    try:
        root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError, OSError):
        return targets
    for rel in root:
        rid = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        if rid and target:
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            targets[rid] = target
    return targets


def _extract_xlsx(path: Path, sheet_filter: str = "") -> Tuple[Optional[str], str, int]:
    try:
        with zipfile.ZipFile(path) as archive:
            shared = _read_shared_strings(archive)
            names_by_rid = _sheet_names(archive)
            targets_by_rid = _sheet_targets(archive)
            sheet_files = sorted(
                name for name in archive.namelist()
                if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
            )
            if not sheet_files:
                return None, "Keine Tabellenblätter in der Excel-Datei gefunden.", 0
            rid_for_file = {target: rid for rid, target in targets_by_rid.items()}
            selected = []
            for index, file_name in enumerate(sheet_files, start=1):
                rid = rid_for_file.get(file_name, "")
                sheet_name = names_by_rid.get(rid) or f"Blatt {index}"
                if sheet_filter:
                    wanted = sheet_filter.strip().lower()
                    if wanted != sheet_name.lower() and wanted != str(index):
                        continue
                selected.append((index, sheet_name, file_name))
            if not selected:
                return None, f"Tabellenblatt '{sheet_filter}' nicht gefunden.", 0
            output: List[str] = []
            row_count = 0
            for _index, sheet_name, file_name in selected:
                info = archive.getinfo(file_name)
                if info.file_size > MAX_XML_BYTES:
                    output.append(f"Blatt '{sheet_name}': zu gross, uebersprungen.")
                    continue
                root = ET.fromstring(archive.read(file_name))
                lines = [f"Blatt: {sheet_name}"]
                sheet_rows = 0
                for row in root.iter(_S_NS + "row"):
                    if sheet_rows >= MAX_SHEET_ROWS:
                        lines.append("  [...] weitere Zeilen gekuerzt")
                        break
                    values: List[str] = []
                    for cell in row.iter(_S_NS + "c"):
                        cell_type = cell.attrib.get("t", "")
                        value = ""
                        if cell_type == "inlineStr":
                            value = "".join(t.text or "" for t in cell.iter(_S_NS + "t"))
                        else:
                            v_elem = cell.find(_S_NS + "v")
                            raw = v_elem.text if v_elem is not None else ""
                            if cell_type == "s":
                                try:
                                    value = shared[int(raw)]
                                except (ValueError, IndexError):
                                    value = ""
                            elif cell_type == "b":
                                value = "WAHR" if str(raw).strip() == "1" else "FALSCH"
                            else:
                                value = raw or ""
                        value = re.sub(r"\s+", " ", str(value)).strip()
                        if value:
                            values.append(value)
                    if values:
                        lines.append(" | ".join(values))
                        sheet_rows += 1
                        row_count += 1
                output.append("\n".join(lines))
    except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError) as exc:
        return None, f"Excel-Datei (.xlsx) konnte nicht gelesen werden: {exc}", 0
    text = _clean_text("\n\n".join(output))
    if not text:
        return None, "Excel-Datei enthaelt keinen lesbaren Text.", 0
    return text, "", row_count


def _extract_plain(path: Path) -> Tuple[Optional[str], str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read(MAX_DOWNLOAD_CHARS)
    except OSError as exc:
        return None, f"Datei konnte nicht gelesen werden: {exc}"
    if path.suffix.lower() in (".csv", ".tsv"):
        delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
        try:
            rows = []
            for index, row in enumerate(csv.reader(io.StringIO(raw), delimiter=delimiter)):
                if index >= MAX_SHEET_ROWS:
                    rows.append("[... weitere Zeilen gekuerzt]")
                    break
                rows.append(" | ".join(str(cell).strip() for cell in row if str(cell).strip()))
            raw = "\n".join(line for line in rows if line)
        except Exception:
            pass
    text = _clean_text(raw)
    if not text:
        return None, "Datei enthaelt keinen lesbaren Text."
    return text, ""


MAX_DOWNLOAD_CHARS = 2_000_000


def _short_summary(text: str, max_sentences: int = 3, max_chars: int = 450) -> str:
    flat = re.sub(r"\s+", " ", text or "").strip()
    if not flat:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", flat)
    picked: List[str] = []
    for sentence in sentences:
        if not sentence:
            continue
        picked.append(sentence)
        if len(picked) >= max_sentences:
            break
    summary = " ".join(picked).strip()
    if len(summary) > max_chars:
        summary = summary[:max_chars - 3].rstrip() + "..."
    return summary


def read_document(path: str, max_chars: int = DEFAULT_MAX_CHARS,
                  sheet: str = "") -> Tuple[bool, str]:
    """Liest PDF/Word/Excel (und Text) und liefert Kurzfassung + Textauszug."""
    raw = str(path or "").strip()
    if not raw:
        return False, "Parameter 'path' fehlt."
    try:
        target = file_tools.resolve_existing_path(raw)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if not target.is_file():
        return False, f"Datei nicht gefunden: {target.name}."
    try:
        size = target.stat().st_size
    except OSError as exc:
        return False, f"Datei konnte nicht geprueft werden: {exc}"
    if size > MAX_FILE_BYTES:
        return False, (f"Datei ist zu gross ({size} Bytes). Maximal "
                       f"{MAX_FILE_BYTES // (1024 * 1024)} MB erlaubt.")
    try:
        max_chars_i = int(max_chars)
    except (TypeError, ValueError):
        max_chars_i = DEFAULT_MAX_CHARS
    max_chars_i = max(500, min(max_chars_i, MAX_CHARS_LIMIT))
    ext = target.suffix.lower()
    doc_type = ""
    meta = ""
    text: Optional[str] = None
    error = ""
    if ext == ".pdf":
        doc_type = "PDF"
        text, error = _extract_pdf(target)
        if text:
            pages = len([p for p in text.split("\x0c") if p.strip()]) or text.count("\n\n") or 1
            meta = f"PDF mit ca. {pages} Seite(n)"
    elif ext == ".docx":
        doc_type = "Word (DOCX)"
        text, error = _extract_docx(target)
        if text:
            meta = f"{len([p for p in text.splitlines() if p.strip()])} Absaetze/Zeilen"
    elif ext == ".doc":
        doc_type = "Word (DOC)"
        text, error = _extract_doc(target)
    elif ext in (".xlsx", ".xlsm"):
        doc_type = "Excel (XLSX)"
        text, error, rows = _extract_xlsx(target, sheet_filter=str(sheet or ""))
        if text:
            meta = f"{rows} befuellte Zeilen"
    elif ext in (".xls",):
        doc_type = "Excel (XLS)"
        return False, ("Altes Excel-Format (.xls) wird ohne xlrd nicht unterstuetzt. "
                       "Vorschlag: als .xlsx speichern oder Paket xlrd installieren.")
    elif ext in (".txt", ".md", ".csv", ".tsv", ".json", ".log"):
        doc_type = "Text"
        text, error = _extract_plain(target)
    else:
        return False, (f"Dateityp '{ext or '?'}' wird von read_document nicht "
                       "unterstuetzt. Unterstuetzt: PDF, DOCX, DOC, XLSX/XLSM, "
                       "TXT, MD, CSV/TSV.")
    if text is None:
        return False, error or f"Dokument '{target.name}' konnte nicht gelesen werden."
    full_len = len(text)
    excerpt = text[:max_chars_i].rstrip()
    if full_len > max_chars_i:
        excerpt += "\n[... gekuerzt]"
    summary = _short_summary(text)
    header = [f"Dokument: {target.name} (Typ: {doc_type})"]
    if meta:
        header.append(f"Umfang: {meta}; {full_len} Zeichen Text")
    else:
        header.append(f"Umfang: {full_len} Zeichen Text")
    if summary:
        header.append(f"Kurzfassung: {summary}")
    return True, "\n".join(header) + "\n\nText:\n" + excerpt
