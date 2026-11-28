"""Read supported document formats into text and page-aware sections.

The bundled PDF reader is pypdf; it never sends files to a remote service.
We deliberately do not process embedded images or attempt OCR.
"""
from __future__ import annotations

import io
import sys
from pathlib import Path
import zipfile
import xml.etree.ElementTree as ET

# Shipped copy keeps PDF processing available without network or installation.
_VENDOR = Path(__file__).resolve().parent / 'vendor'
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_DOCX_XML_SIZE = 20 * 1024 * 1024
MAX_DOCX_MEMBERS = 3000
MAX_DOCX_TABLE_DEPTH = 32
MAX_TEXT_SIZE = 20 * 1024 * 1024
MAX_PDF_PAGES = 200


def _normalize(text: str) -> str:
    return text.replace('\r\n', '\n').replace('\r', '\n').strip()


def _validate_text(text: str) -> str:
    text = _normalize(text)
    if not text:
        raise ValueError('В документе не найден текст. Для сканов потребуется распознавание текста (OCR).')
    if len(text) > MAX_TEXT_SIZE:
        raise ValueError('Извлечённый текст слишком велик.')
    return text


def _read_text(data: bytes) -> str:
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        try:
            text = data.decode('utf-16')
        except UnicodeError as exc:
            raise ValueError('Не удалось прочитать кодировку текстового файла.') from exc
    else:
        try:
            text = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            try:
                text = data.decode('cp1251')
            except UnicodeDecodeError as exc:
                raise ValueError('Не удалось прочитать кодировку текстового файла.') from exc
    if any(ord(ch) < 32 and ch not in '\t\n\r' for ch in text):
        raise ValueError('Файл не похож на текстовый документ.')
    return _validate_text(text)


def _read_docx(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_DOCX_MEMBERS:
                raise ValueError('В DOCX слишком много файлов.')
            candidates = [entry for entry in members if entry.filename == 'word/document.xml']
            if len(candidates) != 1:
                raise ValueError('Некорректная структура DOCX.')
            info = candidates[0]
            if info.file_size > MAX_DOCX_XML_SIZE:
                raise ValueError('Содержимое документа слишком велико.')
            if info.flag_bits & 1:
                raise ValueError('Защищённые паролем DOCX не поддерживаются.')
            # Read a bounded amount regardless of metadata in an untrusted archive.
            with archive.open(info) as stream:
                xml = stream.read(MAX_DOCX_XML_SIZE + 1)
            if len(xml) > MAX_DOCX_XML_SIZE:
                raise ValueError('Содержимое документа слишком велико.')
        # Office documents do not need a DTD. Reject entity definitions before parsing.
        xml_ascii = xml.replace(b'\x00', b'').lower()
        if b'<!doctype' in xml_ascii or b'<!entity' in xml_ascii:
            raise ValueError('Документ содержит неподдерживаемые определения XML.')
        root = ET.fromstring(xml)
    except ValueError:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError, ET.ParseError, NotImplementedError) as exc:
        raise ValueError('Не удалось прочитать документ DOCX.') from exc

    ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    paragraphs = []
    paragraph_stack = []
    cell_stack = []
    row_stack = []

    def emit(text):
        text = text.strip()
        if text:
            (cell_stack[-1] if cell_stack else paragraphs).append(text)

    def flush_paragraph():
        if paragraph_stack and paragraph_stack[-1]:
            # Each piece of text is joined once, even for deeply nested shapes.
            emit(''.join(paragraph_stack[-1]))
            paragraph_stack[-1].clear()

    # Keep document order and visit each XML element once. Text boxes inside
    # paragraphs can themselves contain paragraphs and nested tables.
    stack = [(root, False)]
    while stack:
        node, closing = stack.pop()
        tag = node.tag
        if closing:
            if tag == ns + 'p':
                flush_paragraph()
                paragraph_stack.pop()
            elif tag == ns + 'tc' and cell_stack:
                cell = cell_stack.pop()
                if row_stack:
                    row_stack[-1].append('\n'.join(cell))
                else:
                    for block in cell:
                        emit(block)
            elif tag == ns + 'tr' and row_stack:
                cells = row_stack.pop()
                if any(cells):
                    emit('\t'.join(cells))
            continue
        if tag == ns + 'p':
            flush_paragraph()
            paragraph_stack.append([])
        elif tag == ns + 'tr':
            flush_paragraph()
            # Concatenation across nested tables costs at most this many passes
            # over the text, even for adversarially deep document structures.
            if len(row_stack) >= MAX_DOCX_TABLE_DEPTH:
                raise ValueError('Слишком глубокая вложенность таблиц DOCX.')
            row_stack.append([])
        elif tag == ns + 'tc':
            flush_paragraph()
            cell_stack.append([])
        elif paragraph_stack:
            if tag == ns + 't' and node.text:
                paragraph_stack[-1].append(node.text)
            elif tag == ns + 'tab':
                paragraph_stack[-1].append('\t')
            elif tag in (ns + 'br', ns + 'cr'):
                paragraph_stack[-1].append('\n')
        stack.append((node, True))
        stack.extend((child, False) for child in reversed(node))
    return _validate_text('\n\n'.join(paragraphs))


def _read_pdf(data: bytes) -> list[dict]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValueError('Не найден входящий в комплект модуль pypdf. Проверьте целостность папки vendor. Для сканов требуется OCR.') from exc
    if b'%PDF-' not in data[:1024]:
        raise ValueError('Файл не похож на PDF.')
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ValueError('PDF с паролем не поддерживается. Сначала сохраните незашифрованную копию.')
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError(f'В PDF слишком много страниц: максимум {MAX_PDF_PAGES}.')
        sections = []
        total_chars = 0
        for number, page in enumerate(reader.pages, 1):
            text = _normalize(page.extract_text() or '')
            if text:
                total_chars += len(text)
                if total_chars > MAX_TEXT_SIZE:
                    raise ValueError('Извлечённый текст слишком велик.')
                sections.append({'text': text, 'page': number})
        if not sections:
            raise ValueError('В PDF не найден текст. Для сканов потребуется распознавание текста (OCR).')
        return sections
    except ValueError:
        raise
    except Exception as exc:
        # pypdf raises several parser-specific error types; never expose content.
        raise ValueError('Не удалось прочитать PDF. Убедитесь, что файл не повреждён.') from exc


def extract_document(filename: str, data: bytes) -> dict:
    """Return {'text': str, 'sections': [{'text': str, 'page': int | None}]}.

    Page numbers are available for text PDFs only. Other formats have one section
    with page=None because DOCX pagination depends on the rendering environment.
    Raises ValueError on unsupported, empty, invalid, or oversized documents.
    """
    if not isinstance(filename, str) or not isinstance(data, bytes):
        raise ValueError('Некорректный файл.')
    if len(data) > MAX_FILE_SIZE:
        raise ValueError('Файл слишком большой: максимум 10 МБ.')
    suffix = Path(filename).suffix.lower()
    if suffix in ('.txt', '.md'):
        text = _read_text(data)
        return {'text': text, 'sections': [{'text': text, 'page': None}]}
    if suffix == '.docx':
        text = _read_docx(data)
        return {'text': text, 'sections': [{'text': text, 'page': None}]}
    if suffix == '.pdf':
        sections = _read_pdf(data)
        return {'text': _validate_text('\n\n'.join(x['text'] for x in sections)), 'sections': sections}
    raise ValueError('Поддерживаются файлы TXT, MD, DOCX и PDF.')
