"""XLSX archive safety, checked before openpyxl opens the file.

openpyxl trusts the zip's records and reads several parts whole (even in read-only mode), so
every limit here is applied to sizes that have first been proven true:

1. From the central directory alone: at most MAX_MEMBERS parts and MAX_UNCOMPRESSED in total;
   only stored or deflated, unencrypted parts; no two parts sharing compressed bytes (so the
   inflate work is bounded by the upload size); the per-part caps.
2. [Content_Types].xml and the workbook relationships are inflated (bounded) and read. Every
   part except plain worksheets (see _worksheets; openpyxl streams them) is capped at
   MAX_OTHER_PART; the parts openpyxl finds by content type must have their standard names.
3. Every part is inflated in _CHUNK steps and must give exactly its declared size and CRC.
"""

from __future__ import annotations

import io
import posixpath
import re
import struct
import zipfile
import zlib
from collections.abc import Iterator
from xml.etree import ElementTree

from app.errors import InvalidFileError

_MB = 1024 * 1024
MAX_UNCOMPRESSED = 100 * _MB
MAX_MEMBERS = 10_000
MAX_OTHER_PART = 5 * _MB

_CONTENT_TYPES = "[Content_Types].xml"
_WORKBOOK_RELS = "xl/_rels/workbook.xml.rels"
# Parts with their own cap (lowercase names). Worksheets the workbook declares are streamed and
# limited only by MAX_UNCOMPRESSED; every other part gets MAX_OTHER_PART.
MAX_PART = {
    "xl/sharedstrings.xml": 20 * _MB,
    "xl/styles.xml": 5 * _MB,
    _CONTENT_TYPES.lower(): _MB,
    _WORKBOOK_RELS: _MB,
}
# Content types (Override elements) openpyxl locates by declaration, not by name, and the name
# each must have so the caps apply to it.
_STANDARD_PARTS = (
    (".sharedStrings+xml", "xl/sharedstrings.xml"),
    (".styles+xml", "xl/styles.xml"),
    (".sheet.main+xml", "xl/workbook.xml"),
    (".template.main+xml", "xl/workbook.xml"),
    (".sheet.macroEnabled.main+xml", "xl/workbook.xml"),
    (".template.macroEnabled.main+xml", "xl/workbook.xml"),
)
_WORKSHEET_TYPES = frozenset(
    {
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet",
        "http://purl.oclc.org/ooxml/officeDocument/relationships/worksheet",
    }
)
_WORKSHEET_NAME = re.compile(r"xl/worksheets/[^/]+\.xml")
_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_REFUSED_FLAGS = 0x01 | 0x20 | 0x40  # encrypted, patched data, strong encryption
_LOCAL_HEADER = struct.Struct("<4s22xHH")  # signature, then name and extra-field lengths
_ZIP_MAGIC = b"PK\x03\x04"
_CHUNK = 64 * 1024

NOT_XLSX = "This file is not a valid .xlsx workbook."
TOO_MUCH_TEXT = "This workbook has too much text to be read safely."
_ARCHIVE_ERRORS = (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, zlib.error, struct.error)


def check_xlsx(data: bytes) -> None:
    """Raise InvalidFileError unless the archive is safe for openpyxl to open."""
    if not data.startswith(_ZIP_MAGIC) or not zipfile.is_zipfile(io.BytesIO(data)):
        raise InvalidFileError(NOT_XLSX)
    view = memoryview(data)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
        _check_directory(members)
        spans = _data_spans(view, members)
        content_types = _small_part(view, members, spans, _CONTENT_TYPES)
        workbook_rels = _small_part(view, members, spans, _WORKBOOK_RELS)
        names = {info.filename for info in members}
        if not content_types or "xl/workbook.xml" not in names:
            raise InvalidFileError(NOT_XLSX)
        if any(name.lower().endswith("vbaproject.bin") for name in names) or (
            b"macroenabled" in content_types.lower()
        ):
            raise InvalidFileError("Macro-enabled spreadsheets are not accepted.")
        _check_declared_parts(content_types)
        _check_other_parts(members, _worksheets(workbook_rels))
        for info, span in zip(members, spans, strict=True):
            _verified(view, info, span, keep=False)
    except _ARCHIVE_ERRORS as exc:
        raise InvalidFileError(NOT_XLSX) from exc


def _check_directory(members: list[zipfile.ZipInfo]) -> None:
    if len(members) > MAX_MEMBERS:
        raise InvalidFileError("This workbook has too many parts to be read safely.")
    if sum(info.file_size for info in members) > MAX_UNCOMPRESSED:
        raise InvalidFileError("This workbook expands to more than 100 MB and cannot be read.")
    for info in members:
        limit = MAX_PART.get(info.filename.lower())
        if limit is not None and info.file_size > limit:
            raise InvalidFileError(TOO_MUCH_TEXT)
    for info in members:  # Excel writes nothing else
        if info.compress_type not in _METHODS or info.flag_bits & _REFUSED_FLAGS:
            raise InvalidFileError(NOT_XLSX)


def _data_spans(view: memoryview, members: list[zipfile.ZipInfo]) -> list[tuple[int, int]]:
    """Each member's compressed bytes as (start, end); refuse members that share any bytes.

    Without this, thousands of directory entries could point at the same few MB, and the
    inflate work would be multiplied by the number of entries.
    """
    spans = []
    for info in members:
        signature, name_len, extra_len = _LOCAL_HEADER.unpack_from(view, info.header_offset)
        if signature != _ZIP_MAGIC:
            raise InvalidFileError(NOT_XLSX)
        start = info.header_offset + _LOCAL_HEADER.size + name_len + extra_len
        end = start + info.compress_size
        if end > len(view):
            raise InvalidFileError(NOT_XLSX)
        spans.append((start, end))
    ordered = sorted(
        (info.header_offset, end) for info, (_, end) in zip(members, spans, strict=True)
    )
    for (_, end), (next_header, _) in zip(ordered, ordered[1:], strict=False):
        if end > next_header:  # also catches two entries with the same header offset
            raise InvalidFileError(NOT_XLSX)
    return spans


def _small_part(
    view: memoryview, members: list[zipfile.ZipInfo], spans: list[tuple[int, int]], name: str
) -> bytes:
    """A capped part's verified content (the last entry wins, as in zipfile), or b""."""
    found = b""
    for info, span in zip(members, spans, strict=True):
        if info.filename == name:
            found = _verified(view, info, span, keep=True)
    return found


def _verified(
    view: memoryview, info: zipfile.ZipInfo, span: tuple[int, int], *, keep: bool
) -> bytes:
    """Inflate one member in bounded steps; refuse it unless size and CRC match its record.

    Returns the content when keep is True (only for small, capped parts), else b"".
    """
    raw = view[span[0] : span[1]]
    if info.compress_type == zipfile.ZIP_STORED:
        chunks: Iterator[bytes | memoryview] = _stored(raw)
    else:
        chunks = _inflated(raw)
    kept = bytearray()
    total = crc = 0
    for chunk in chunks:
        total += len(chunk)
        if total > info.file_size:
            raise InvalidFileError(NOT_XLSX)
        crc = zlib.crc32(chunk, crc)
        if keep:
            kept += chunk
    if total != info.file_size or crc != info.CRC:
        raise InvalidFileError(NOT_XLSX)
    return bytes(kept)


def _stored(raw: memoryview) -> Iterator[memoryview]:
    for start in range(0, len(raw), _CHUNK):
        yield raw[start : start + _CHUNK]


def _inflated(raw: memoryview) -> Iterator[bytes]:
    """Raw deflate output, at most _CHUNK bytes at a time, whatever the compression ratio."""
    if not raw:  # some writers store an empty part as deflated with no data
        return
    inflater = zlib.decompressobj(-zlib.MAX_WBITS)
    for start in range(0, len(raw), _CHUNK):
        if inflater.eof:  # compressed bytes after the end of the stream
            raise InvalidFileError(NOT_XLSX)
        pending: bytes | memoryview = raw[start : start + _CHUNK]
        while pending and not inflater.eof:
            yield inflater.decompress(pending, _CHUNK)
            pending = inflater.unconsumed_tail
    while not inflater.eof:
        out = inflater.decompress(b"", _CHUNK)
        if not out:  # the stream is cut short
            raise InvalidFileError(NOT_XLSX)
        yield out
    if inflater.unused_data:
        raise InvalidFileError(NOT_XLSX)


def _xml(content: bytes) -> ElementTree.Element:
    try:
        # openpyxl parses these same parts with the same parser next; they are at most 1 MB,
        # and expat's amplification limits are pinned by test_expat_limits_entity_amplification.
        return ElementTree.fromstring(content)  # noqa: S314
    except ElementTree.ParseError as exc:
        raise InvalidFileError(NOT_XLSX) from exc


def _check_declared_parts(content_types: bytes) -> None:
    """The parts openpyxl finds by content type must have the names the caps apply to."""
    for element in _xml(content_types):
        if not element.tag.endswith("Override"):
            continue
        content_type = element.get("ContentType", "")
        part = element.get("PartName", "").lstrip("/").lower()
        for suffix, expected in _STANDARD_PARTS:
            if content_type.endswith(suffix) and part != expected:
                raise InvalidFileError(NOT_XLSX)


def _worksheets(workbook_rels: bytes) -> frozenset[str]:
    """Lowercase names of the parts openpyxl will only stream as worksheets.

    A part is exempt from MAX_OTHER_PART only if it is xl/worksheets/<name>.xml, an internal
    relationship with exactly a worksheet type names it, and no other relationship does. A
    workbook with any chartsheet exempts nothing: openpyxl parses chartsheets, and the drawings
    and charts they point at, whole (it spots them with "chartsheet" in the type).
    """
    if not workbook_rels:
        return frozenset()
    worksheets: set[str] = set()
    others: set[str] = set()
    for element in _xml(workbook_rels):
        if not element.tag.endswith("Relationship"):
            continue
        kind = element.get("Type", "")
        if "chartsheet" in kind.lower():
            return frozenset()
        target = element.get("Target", "")
        if element.get("TargetMode", "").lower() == "external":
            others.add(target.lower())  # openpyxl uses an external target as written
            continue
        name = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        name = posixpath.normpath(name).lower()
        (worksheets if kind in _WORKSHEET_TYPES else others).add(name)
    return frozenset(
        name for name in worksheets - others if _WORKSHEET_NAME.fullmatch(name) is not None
    )


def _check_other_parts(members: list[zipfile.ZipInfo], worksheets: frozenset[str]) -> None:
    for info in members:
        name = info.filename.lower()
        if name in MAX_PART or name in worksheets:
            continue
        if info.file_size > MAX_OTHER_PART:
            raise InvalidFileError(TOO_MUCH_TEXT)
