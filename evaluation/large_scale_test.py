#!/usr/bin/env python3
"""Local-only retrieval stress test against four supplied documents.

Generated cases are provisional, not expert-labelled employee questions. The
per-case report contains document text and must remain in the private contour.
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import http.client
import json
from pathlib import Path
import random
import re
import sqlite3
import statistics
import time

WORD = re.compile(r'[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё-]*')
PARAGRAPH = re.compile(r'^\d{1,3}(?:\.\d{1,3}){1,4}\.\s+')


def norm(value):
    return ' '.join(value.casefold().replace('ё', 'е').split())


def typo(text):
    for match in WORD.finditer(text):
        word = match.group()
        if len(word) < 7:
            continue
        for pos in range(2, len(word) - 2):
            if word[pos] != word[pos + 1]:
                return text[:match.start()] + word[:pos] + word[pos + 1] + word[pos] + word[pos + 2:] + text[match.end():]
    return text


def generate_cases(rows):
    rng = random.Random(20261126)
    cases, seen_questions = [], set()
    for row in sorted(rows, key=lambda item: item['name']):
        others = [norm(other['text']) for other in rows if other['id'] != row['id']]
        paragraphs = re.split(r'\n\s*\n', row['text'])
        pool = []
        for block in paragraphs:
            if not PARAGRAPH.match(block) or len(block) < 90:
                continue
            match = PARAGRAPH.match(block)
            section = match.group().strip().rstrip('.')
            body = block[match.end():].replace('\n', ' ')
            words = list(WORD.finditer(body))
            if len(words) < 10:
                continue
            phrases = []
            for i in range(0, len(words) - 6):
                phrase = body[words[i].start():words[i + 6].end()].strip()
                if '\t' in phrase or len(phrase) < 38 or any(norm(phrase) in other for other in others):
                    continue
                if typo(phrase) == phrase:
                    continue
                phrases.append(phrase)
            if phrases:
                pool.append((section, phrases[0]))
        if len(pool) < 40:
            raise ValueError(f'Недостаточно уникальных пунктов в документе {row["name"]}: {len(pool)}')
        for section, phrase in rng.sample(pool, 40):
            candidates = [
                ('direct', phrase + '?'),
                ('where', 'Где в регламенте указано: ' + phrase + '?'),
                ('context', 'Пожалуйста, найдите условия: ' + phrase + '?'),
                ('typo', 'В каком порядке ' + typo(phrase) + '?'),
                ('detail', 'Покажите информацию по вопросу: ' + phrase + '?'),
            ]
            for category, question in candidates:
                key = norm(question)
                if key in seen_questions:
                    raise ValueError('Генератор сформировал повтор запроса.')
                seen_questions.add(key)
                cases.append({'id': f'P{len(cases)+1:04d}', 'category': category,
                              'question': question, 'expected_id': row['id'],
                              'section': section, 'expected_quote': phrase})
    no_answer_stems = ['Какой кодовый маркер хранится в регламенте', 'Где указан внутренний тестовый идентификатор',
                       'Кто утверждает демонстрационный проверочный код', 'Какой номер контрольной метки назначен',
                       'Кому передают искусственный код испытания']
    all_text = norm(' '.join(row['text'] for row in rows))
    for number in range(100):
        marker = 'ZXQ' + hashlib.sha256(str(number).encode()).hexdigest()[:16]
        assert norm(marker) not in all_text
        question = f'{no_answer_stems[number % len(no_answer_stems)]} {marker}?'
        cases.append({'id': f'N{number+1:03d}', 'category': 'invented_marker', 'question': question, 'marker': marker})
    subjects = ['Кто подписывает договор с субподрядчиком', 'Кто отвечает за согласование проекта',
                'Когда можно начать работы без договора', 'Как согласовать бюджет проекта',
                'Кто назначает руководителя проекта', 'Как подготовить расчёт трудозатрат',
                'Как инициировать заявку на пресейл', 'Можно ли использовать бюджетную оценку в конкурсе',
                'Кто выбирает подрядчика', 'Как изменить сроки проекта']
    forms = [lambda s: s + '?', lambda s: 'Подскажите, ' + s.lower() + '?',
             lambda s: 'Уточните, пожалуйста: ' + s.lower() + '?', lambda s: 'Объясните, ' + s.lower() + '?',
             lambda s: 'Где сказано, ' + s.lower() + '?', lambda s: 'По какому регламенту: ' + s.lower() + '?',
             lambda s: 'Найдите, пожалуйста: ' + s.lower() + '?', lambda s: 'Интересует: ' + s.lower() + '?',
             lambda s: 'Помогите понять, ' + s.lower() + '?', lambda s: 'Нужна информация: ' + s.lower() + '?']
    for number, (subject, form) in enumerate(((s, f) for s in subjects for f in forms), 1):
        cases.append({'id': f'A{number:03d}', 'category': 'ambiguous_candidate', 'question': form(subject)})
    if len(cases) != 1000 or len({norm(c['question']) for c in cases}) != 1000:
        raise ValueError('Ожидались 1000 различных запросов.')
    return cases


def percentile(values, fraction):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round((len(ordered) - 1) * fraction))] if ordered else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=18773)
    parser.add_argument('--limit', type=int, choices=(3, 5, 10), default=5)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or not args.database.is_file():
        parser.error('Нужна существующая тестовая база и корректный порт.')
    with sqlite3.connect('file:' + str(args.database.resolve()) + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute('SELECT id,name,title,text,source_url FROM documents')]
    if len(rows) != 4:
        raise ValueError('В тестовой базе должны быть ровно четыре документа.')
    cases = generate_cases(rows)
    by_id = {row['id']: row for row in rows}
    args.output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    details = args.output_dir / 'cases.jsonl'
    summary_file = args.output_dir / 'summary.json'
    if details.exists() or summary_file.exists():
        raise FileExistsError('Каталог результатов уже содержит отчёт; укажите новый каталог.')
    flags = 0o600
    import os
    outfd = os.open(details, os.O_WRONLY | os.O_CREAT | os.O_EXCL, flags)
    statistics_by_category = defaultdict(Counter)
    latencies, errors, citations_checked, citations_invalid, sources_checked, sources_invalid = [], 0, 0, 0, 0, 0
    t0 = time.perf_counter()
    with os.fdopen(outfd, 'w', encoding='utf-8') as output:
        for number, case in enumerate(cases, 1):
            payload = json.dumps({'question': case['question'], 'status': 'all', 'generate_answer': True, 'limit': args.limit}, ensure_ascii=False).encode()
            connection = http.client.HTTPConnection('127.0.0.1', args.port, timeout=90)
            started = time.perf_counter()
            try:
                connection.request('POST', '/api/search', payload, {'Content-Type': 'application/json'})
                response = connection.getresponse()
                raw = response.read()
                elapsed = (time.perf_counter() - started) * 1000
                status = response.status
                data = json.loads(raw)
            except (OSError, ValueError) as exc:
                elapsed = (time.perf_counter() - started) * 1000
                status, data = 0, {'error_type': type(exc).__name__}
            finally:
                connection.close()
            category = statistics_by_category[case['category']]
            category['requests'] += 1
            if status != 200:
                category['errors'] += 1
                errors += 1
                record = {**case, 'http_status': status, 'latency_ms': round(elapsed, 3), 'error': data.get('error', data.get('error_type'))}
            else:
                latencies.append(elapsed)
                hits = data.get('results', [])
                found_ids = [hit.get('document_id') for hit in hits]
                category['with_results'] += bool(hits)
                category['with_clarification'] += bool(data.get('clarification'))
                category['with_extract'] += bool(data.get('answer'))
                record = {**case, 'http_status': status, 'latency_ms': round(elapsed, 3),
                          'returned_documents': [by_id[x]['name'] if x in by_id else 'неизвестный документ' for x in found_ids],
                          'clarification': bool(data.get('clarification')), 'extract_shown': bool(data.get('answer'))}
                if 'expected_id' in case:
                    expected = case['expected_id']
                    evidence_ranks = [i for i, hit in enumerate(hits, 1) if hit.get('document_id') == expected and norm(case['expected_quote']) in norm(hit.get('text', ''))]
                    category['expected_document_found'] += expected in found_ids
                    category['evidence_found'] += bool(evidence_ranks)
                    category['evidence_first'] += 1 in evidence_ranks
                    record.update({'expected_document': by_id[expected]['name'], 'document_found': expected in found_ids,
                                   'evidence_rank': evidence_ranks[0] if evidence_ranks else None})
                for hit in hits:
                    sources_checked += 1
                    original = by_id.get(hit.get('document_id'))
                    if not original or hit.get('source_url') != original['source_url']:
                        sources_invalid += 1
                    for citation in hit.get('citations', []):
                        citations_checked += 1
                        doc = by_id.get(hit.get('document_id'))
                        quote = citation.get('quote', '')
                        if not quote or quote not in hit.get('text', '') or not doc or norm(quote) not in norm(doc['text']):
                            citations_invalid += 1
            output.write(json.dumps(record, ensure_ascii=False) + '\n')
            if number % 100 == 0:
                print(f'Проверено запросов: {number}/1000; ошибок: {errors}', flush=True)
    report = {'created_at': datetime.now(timezone.utc).isoformat(), 'documents': 4, 'requests': len(cases), 'limit': args.limit,
              'unique_questions': len({norm(c['question']) for c in cases}), 'errors': errors,
              'elapsed_seconds': round(time.perf_counter() - t0, 3),
              'latency_ms': {'p50': round(statistics.median(latencies), 3) if latencies else None,
                             'p95': round(percentile(latencies, .95), 3) if latencies else None,
                             'p99': round(percentile(latencies, .99), 3) if latencies else None,
                             'over_60_seconds': sum(x >= 60000 for x in latencies)},
              'citations_checked': citations_checked, 'citations_invalid': citations_invalid,
              'sources_checked': sources_checked, 'sources_invalid': sources_invalid,
              'categories': {key: dict(value) for key, value in statistics_by_category.items()},
              'note': 'Generated retrieval probes, not independent expert annotations or full answer correctness.'}
    fd = os.open(summary_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, flags)
    with os.fdopen(fd, 'w', encoding='utf-8') as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
