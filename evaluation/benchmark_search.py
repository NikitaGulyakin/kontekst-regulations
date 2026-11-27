#!/usr/bin/env python3
"""Reproducible synthetic benchmark of the in-process lexical search only."""
import argparse
import json
import platform
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from retrieval import SearchIndex


def percentile(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int((len(ordered) - 1) * q + 0.5))]


def main():
    parser = argparse.ArgumentParser(description='Измерение лексического поиска на вымышленных данных')
    parser.add_argument('--documents', type=int, default=300)
    parser.add_argument('--iterations', type=int, default=60)
    args = parser.parse_args()
    if not 1 <= args.documents <= 5000 or not 3 <= args.iterations <= 10000:
        parser.error('Документов: 1–5000, повторений: 3–10000.')
    documents = []
    for number in range(args.documents):
        paragraphs = []
        for section in range(12):
            phrase = ('Агентский договор подписывает директор подразделения. '
                      if section == 0 and number % 15 == 0 else
                      'Агентский договор согласует назначенный сотрудник подразделения. ')
            paragraphs.append((f'Раздел {section + 1}. {phrase}'
                               'После проверки документов и условий ответственный направляет заявку в отдел. ') * 6)
        documents.append({'id': str(number), 'name': f'Тестовый регламент {number}', 'text': '\n\n'.join(paragraphs)})
    started = time.perf_counter()
    index = SearchIndex(documents)
    index_ms = (time.perf_counter() - started) * 1000
    queries = ['Кто подписывает агентский договор?', 'Кто согласует агентский договор?',
               'Кто проверяет заявку?', 'Какие условия действуют для документа?']
    latencies = []
    by_query = {query: [] for query in queries}
    result_counts = []
    for iteration in range(args.iterations):
        question = queries[iteration % len(queries)]
        started = time.perf_counter()
        hits = index.search(question)
        elapsed = (time.perf_counter() - started) * 1000
        latencies.append(elapsed)
        by_query[question].append(elapsed)
        result_counts.append(len(hits))
    print(json.dumps({'python': platform.python_version(), 'platform': platform.platform(),
        'documents': args.documents, 'passages': len(index.passages), 'iterations': args.iterations,
        'index_ms': round(index_ms, 2), 'search_ms': {'median': round(statistics.median(latencies), 3),
        'p95': round(percentile(latencies, .95), 3), 'p99': round(percentile(latencies, .99), 3)},
        'query_median_ms': {query: round(statistics.median(samples), 3) for query, samples in by_query.items()},
        'result_counts_by_query': result_counts[:len(queries)],
        'scope': 'synthetic in-process lexical search; excludes HTTP, model, mail and concurrency'}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
