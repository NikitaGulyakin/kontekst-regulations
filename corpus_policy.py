"""Configuration for separating the four approved regulations from test data."""
import json
import os
from pathlib import Path
import re


class CorpusConfigurationError(Exception):
    pass


def permitted_hashes():
    """Return four approved hashes, or None in explicitly enabled development mode."""
    mode = os.environ.get('ASSISTANT_CORPUS_MODE', 'restricted')
    if mode == 'development':
        return None
    if mode != 'restricted':
        raise CorpusConfigurationError('Некорректный режим базы документов.')
    path = os.environ.get('ASSISTANT_CORPUS_MANIFEST', '')
    if not path:
        raise CorpusConfigurationError('Список четырёх разрешённых регламентов не настроен.')
    try:
        with Path(path).open(encoding='utf-8') as file:
            manifest = json.load(file)
        values = manifest['sha256']
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        raise CorpusConfigurationError('Не удалось прочитать список разрешённых регламентов.') from None
    if (not isinstance(values, list) or len(values) != 4 or
            any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value) for value in values) or
            len(set(values)) != 4):
        raise CorpusConfigurationError('Список должен содержать четыре разных SHA-256 оригиналов.')
    return frozenset(values)
