#!/usr/bin/env python3
"""Controlled 2,000-query test, using synthetic documents and a temporary server."""
from collections import Counter, defaultdict
import argparse
import http.client
import json
import os
from pathlib import Path
import statistics
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ['ASSISTANT_CORPUS_MODE'] = 'development'
import app

# Everything below is invented for evaluation and is not company policy.
FACTS = [
    ('Кто подписывает агентский договор', 'При каком условии подписывают агентский договор', 'Агентский договор подписывает {role} только при наличии доверенности.'),
    ('Кто согласует расчёт трудозатрат', 'При каком условии согласуют расчёт трудозатрат', 'Расчёт трудозатрат согласует {role} только после проверки условий.'),
    ('Кто проверяет заявку на проект', 'При каком условии проверяют заявку на проект', 'Заявку на проект проверяет {role} только после получения документов.'),
    ('Кто оплачивает работы по проекту', 'При каком условии оплачивают работы по проекту', 'Работы по проекту оплачивает {role} только после приёмки.'),
    ('Кто выдаёт оборудование', 'При каком условии выдают оборудование', 'Оборудование выдаёт {role} только после регистрации заявки.'),
    ('Кто подготавливает расчёт трудозатрат', 'При каком условии подготавливают расчёт трудозатрат', 'Расчёт трудозатрат подготавливает {role} только после получения требований.'),
    ('Кто восстанавливает учётную запись', 'При каком условии восстанавливают учётную запись', 'Учётную запись восстанавливает {role} только после проверки личности.'),
    ('Кто расторгает агентский договор', 'При каком условии расторгают агентский договор', 'Агентский договор расторгает {role} только после письменного согласования.'),
    ('Кто создаёт заявку на проект', 'При каком условии создают заявку на проект', 'Заявку на проект создаёт {role} только после получения требований.'),
    ('Кто отменяет заявку на проект', 'При каком условии отменяют заявку на проект', 'Заявку на проект отменяет {role} только после уведомления инициатора.'),
]
MISSING = [
    'Какой номер телефона юриста', 'Сколько дней длится проверка договора', 'Какой email службы качества',
    'Где узнать пароль от системы', 'Какая сумма штрафа за нарушение регламента',
    'Сколько стоит услуга внешнего подрядчика', 'Кто уничтожает агентский договор',
    'Кто возвращает оборудование', 'Кто отклоняет заявку на проект', 'Кто удаляет расчёт трудозатрат',
]
OUTSIDE = [
    'Какой прогноз погоды на завтра', 'Как приготовить борщ', 'Выиграет ли футбольная команда',
    'Как научиться плавать', 'Сколько калорий в яблоке', 'Как выбрать семейный отпуск',
    'Порекомендуй фильм', 'Почему кошка спит', 'Как ухаживать за комнатными растениями', 'Кто написал роман',
]
PREFIXES = ['', 'Подскажите, ', 'Пожалуйста, ', 'Уточните, ', 'Объясните, ',
            'Помогите узнать: ', 'Найдите ответ: ', 'Интересует: ', 'Вопрос: ', 'Хотелось бы узнать: ']
SUFFIXES = ['?', ' в регламенте?', ' по процессу?', ' для проекта?']
DEPARTMENTS = [('dbrct', 'Регламент ДБРЦТ', 'руководитель отдела'),
               ('security', 'Регламент Дирекции ИБ', 'юрист'),
               ('technical', 'Регламент Технической дирекции', 'менеджер проекта')]


def forms(text, count):
    return [prefix + text[0].lower() + text[1:] + suffix if prefix else text + suffix
            for prefix in PREFIXES for suffix in SUFFIXES][:count]


def dataset():
    docs, cases = [], []
    for dept, title, role in DEPARTMENTS:
        paragraphs = [f'{i}.1. ' + fact[2].format(role=role) for i, fact in enumerate(FACTS, 1)]
        docs.append({'id': dept, 'title': title, 'text': '\n\n'.join(paragraphs)})
        for question, _, template in FACTS:
            for text in forms(question, 20):
                cases.append({'category': 'department', 'question': text, 'department': dept,
                              'expected_document': dept, 'evidence': template.format(role=role)})
    docs.append({'id': 'glossary', 'title': 'Тестовый словарь', 'text': '1.1. Термин «заявка» обозначает тестовый запрос на проект.'})
    for question, _, _ in FACTS:
        for text in forms(question, 40):
            cases.append({'category': 'ambiguity', 'question': text, 'department': 'all'})
    for question in MISSING:
        for text in forms(question, 40):
            cases.append({'category': 'missing', 'question': text, 'department': 'all'})
    for question in OUTSIDE:
        for text in forms(question, 20):
            cases.append({'category': 'outside', 'question': text, 'department': 'all'})
    for i, (_, question, template) in enumerate(FACTS):
        dept, _, role = DEPARTMENTS[i % len(DEPARTMENTS)]
        for text in forms(question, 40):
            cases.append({'category': 'conditions', 'question': text, 'department': dept,
                          'expected_document': dept, 'evidence': template.format(role=role)})
    if len(cases) != 2000:
        raise RuntimeError('Expected 2000 queries')
    if len({(case['category'], case['question'], case['department']) for case in cases}) != 2000:
        raise RuntimeError('Duplicate scenario')
    return docs, cases


def quantile(data, q):
    values = sorted(data)
    return round(values[min(len(values) - 1, round((len(values) - 1) * q))], 3) if values else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.output.exists():
        raise FileExistsError('Укажите новый файл отчёта.')
    docs, cases = dataset()
    with tempfile.TemporaryDirectory(prefix='synthetic-agent-') as directory:
        app.DB_PATH = Path(directory) / 'synthetic.sqlite3'
        app.clear_search_cache()
        app.init_db()
        with app.connect() as db:
            for doc in docs:
                # App metadata accepts UUID-shaped identifiers; all content here is synthetic.
                identifier = {'dbrct':'a'*32, 'security':'b'*32, 'technical':'c'*32, 'glossary':'d'*32}[doc['id']]
                doc['database_id'] = identifier
                db.execute('INSERT INTO documents (id,name,text,created_at,title,status) VALUES (?,?,?,?,?,?)',
                           (identifier, doc['id'] + '.txt', doc['text'], '2026-01-01', doc['title'], 'current'))
        server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        app.PORT = server.server_port
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        by_id = {doc['id']: doc for doc in docs}
        categories, timings, records = defaultdict(Counter), [], []
        try:
            for i, case in enumerate(cases, 1):
                connection = http.client.HTTPConnection('127.0.0.1', app.PORT, timeout=30)
                payload = json.dumps({'question':case['question'], 'department':case['department'],
                                      'status':'all', 'generate_answer':True, 'limit':5}, ensure_ascii=False).encode()
                start = time.perf_counter()
                try:
                    connection.request('POST', '/api/search', payload, {'Content-Type':'application/json'})
                    response = connection.getresponse()
                    data = json.loads(response.read())
                    elapsed = (time.perf_counter() - start) * 1000
                    status = response.status
                except (OSError, ValueError) as exc:
                    elapsed = (time.perf_counter() - start) * 1000
                    status, data = 0, {'error':type(exc).__name__}
                finally:
                    connection.close()
                counters = categories[case['category']]
                counters['total'] += 1
                record = {**case, 'status':status, 'latency_ms':round(elapsed, 3)}
                if status != 200:
                    counters['errors'] += 1
                    record['error'] = data.get('error')
                else:
                    timings.append(elapsed)
                    hits = data.get('results', [])
                    counters['has_hits'] += bool(hits)
                    counters['clarification'] += bool(data.get('clarification'))
                    counters['extract_shown'] += bool(data.get('answer'))
                    record.update({'has_hits':bool(hits), 'clarification':bool(data.get('clarification')),
                                   'extract_shown':bool(data.get('answer')),
                                   'result_ids':[hit['document_id'] for hit in hits]})
                    if 'evidence' in case:
                        target = by_id[case['expected_document']]['database_id']
                        rank = next((n for n, hit in enumerate(hits, 1) if hit['document_id'] == target and case['evidence'] in hit['text']), None)
                        counters['evidence_found'] += rank is not None
                        counters['evidence_first'] += rank == 1
                        record['evidence_rank'] = rank
                    if case['category'] in ('missing', 'outside'):
                        counters['no_hits'] += not hits
                        # No automatic routing is claimed: the UI currently asks the user.
                records.append(record)
                if i % 250 == 0:
                    print(f'Синтетических запросов: {i}/2000', flush=True)
        finally:
            server.shutdown()
            server.server_close()
            worker.join()
    report = {'requests':len(cases), 'categories':{key:dict(value) for key,value in categories.items()},
              'latency_ms': {'p50':quantile(timings,.5), 'p95':quantile(timings,.95), 'p99':quantile(timings,.99)},
              'limitations':'Synthetic templates; not an independent real-world evaluation. No actual emails were sent.',
              'records':records}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x',encoding='utf-8') as out:
        json.dump(report, out, ensure_ascii=False, indent=2)
    print(json.dumps({key:value for key,value in report.items() if key != 'records'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
