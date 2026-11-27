"""Cheap checks on model citations; not a factual verifier."""
import re

_CITATION = re.compile(r'\[(\d+)\]')


def validate_answer(answer: str, source_count: int) -> list[str]:
    """Return visible cautions when citations are missing or out of range.

    This only checks the numeric form and range. It does not check whether a
    cited passage actually supports a claim, whether the source is current,
    whether the response is complete, or whether it follows safe instructions.
    """
    cited = _CITATION.findall(answer)
    warnings = []
    if not cited:
        warnings.append('В ответе нет ссылок вида [1] на найденные фрагменты.')
    if any(len(number) > 9 or not 1 <= int(number) <= source_count for number in cited):
        warnings.append('Некоторые ссылки ответа указывают на несуществующие фрагменты.')
    return warnings


def source_status_warnings(answer: str, sources: list[dict], today=None) -> list[str]:
    """Report known expired, future or unknown status of sources actually cited.

    Status and dates are supplied by a user and are not independently checked.
    """
    from datetime import date
    today = today or date.today().isoformat()
    references = {int(n) for n in _CITATION.findall(answer) if len(n) <= 9 and 1 <= int(n) <= len(sources)}
    cautions = []
    for number in sorted(references):
        source = sources[number - 1]
        status = source.get('status') or 'unknown'
        if status == 'outdated' or (source.get('effective_until') and source['effective_until'] < today):
            cautions.append(f'[{number}] отмечен устаревшим или срок его действия истёк')
        elif source.get('effective_from') and source['effective_from'] > today:
            cautions.append(f'[{number}] ещё не вступил в силу согласно указанной дате')
        elif status != 'current':
            cautions.append(f'[{number}] имеет неизвестный статус')
    return cautions
