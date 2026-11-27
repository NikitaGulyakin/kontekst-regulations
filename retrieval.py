"""Local document extraction and lexical retrieval for the prototype.

This module deliberately does not generate answers or infer whether a document
is current. Returned passages are evidence for a person to inspect.
"""
from __future__ import annotations

from collections import Counter
from io import BytesIO
import math
from pathlib import Path
import re
import zipfile
import xml.etree.ElementTree as ET

MAX_FILE_SIZE = 10 * 1024 * 1024
MAX_DOCX_XML_SIZE = 20 * 1024 * 1024
_WORDS = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)
_STOPWORDS = frozenset("""а без более бы был была были было быть в вам вас весь во все всего всех вы где да для до его ее ей если есть еще же за из или им их к как какой какая какое какие кем когда кого которая которые который ли мне мы на над наш не него нее них но о об она они оно он от по под при про с со так также такой там то того той том ту у уже у кого чем что чтобы этот эта эти это я кто где зачем почему можно нужно надо должен должна должны необходимо пожалуйста скажите подскажите найти вопрос ответ""".split())


def extract_text(filename: str, data: bytes) -> str:
    """Extract text from UTF-8/Windows-1251 text, Markdown, or DOCX.

    Raises ValueError for invalid or unsupported content. DOCX text is read from
    the main document body; headers, footers, images and comments are excluded.
    """
    if not isinstance(data, bytes):
        raise ValueError("Ожидалось содержимое файла в байтах.")
    if len(data) > MAX_FILE_SIZE:
        raise ValueError("Файл слишком большой: максимум 10 МБ.")
    suffix = Path(filename).suffix.lower()
    if suffix in (".txt", ".md"):
        if b"\x00" in data:
            raise ValueError("Файл не похож на текстовый документ.")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            try:
                text = data.decode("cp1251")
            except UnicodeDecodeError as exc:
                raise ValueError("Не удалось прочитать кодировку текстового файла.") from exc
    elif suffix == ".docx":
        try:
            with zipfile.ZipFile(BytesIO(data)) as archive:
                info = archive.getinfo("word/document.xml")
                if info.file_size > MAX_DOCX_XML_SIZE:
                    raise ValueError("Содержимое документа слишком велико.")
                xml = archive.read(info)
            root = ET.fromstring(xml)
        except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError, RuntimeError) as exc:
            raise ValueError("Не удалось прочитать документ DOCX.") from exc
        ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        paragraphs = []
        for paragraph in root.iter(ns + "p"):
            parts = []
            for node in paragraph.iter():
                if node.tag == ns + "t" and node.text:
                    parts.append(node.text)
                elif node.tag == ns + "tab":
                    parts.append("\t")
                elif node.tag in (ns + "br", ns + "cr"):
                    parts.append("\n")
            line = "".join(parts).strip()
            if line:
                paragraphs.append(line)
        text = "\n\n".join(paragraphs)
    else:
        raise ValueError("Поддерживаются файлы TXT, MD и DOCX.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("В документе не найден текст.")
    return text


def _tokens(text: str) -> list[str]:
    result = []
    for match in _WORDS.finditer(text.lower().replace("ё", "е")):
        word = match.group()
        if len(word) < 3 or word in _STOPWORDS:
            continue
        # Fixed prefixes help match common word forms without dependencies.
        # This is approximate and does not provide semantic understanding.
        result.append(word[:6] if len(word) >= 7 else word)
    return result


def _chunks(text: str, target: int = 750) -> list[str]:
    """Split text into bounded, legible passages, preserving paragraph breaks."""
    paragraphs = re.split(r"\n\s*\n", text)
    units = []
    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        while len(para) > target:
            cut = para.rfind(" ", 0, target + 1)
            if cut < target // 2:
                cut = target
            units.append(para[:cut].strip())
            para = para[cut:].strip()
        if para:
            units.append(para)
    chunks, current = [], ""
    for unit in units:
        if current and len(current) + len(unit) + 2 > target:
            chunks.append(current)
            current = unit
        else:
            current = f"{current}\n\n{unit}" if current else unit
    if current:
        chunks.append(current)
    return chunks


def search(query: str, documents: list[dict], limit: int = 5) -> list[dict]:
    """Find ranked source passages using word-form prefixes and BM25 scoring.

    Each document requires ``id``, ``name`` and ``text`` keys. Results contain
    ``document_id``, ``name``, ``text``, ``score``, and one-based ``chunk``.
    The score is a relative ranking, not confidence or factual verification.
    """
    terms = list(dict.fromkeys(_tokens(query)))
    if not terms or limit <= 0:
        return []
    passages = []
    for document in documents:
        for index, chunk in enumerate(_chunks(document.get("text", "")), 1):
            tokens = _tokens(chunk)
            if tokens:
                passages.append((document, index, chunk, Counter(tokens), len(tokens)))
    if not passages:
        return []
    avg_length = sum(p[4] for p in passages) / len(passages)
    document_frequency = Counter()
    for _, _, _, frequencies, _ in passages:
        for term in terms:
            if term in frequencies:
                document_frequency[term] += 1
    results = []
    for document, index, chunk, frequencies, length in passages:
        score = 0.0
        matched = 0
        for term in terms:
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            matched += 1
            idf = math.log(1 + (len(passages) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
            score += idf * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / avg_length))
        if matched:
            # Prefer passages covering more of the question, while allowing a
            # partial match to be shown honestly as a search result.
            score *= matched / len(terms)
            results.append({"document_id": document["id"], "name": document["name"], "text": chunk,
                            "score": round(score, 4), "chunk": index})
    results.sort(key=lambda result: result["score"], reverse=True)
    return results[:min(limit, 20)]
