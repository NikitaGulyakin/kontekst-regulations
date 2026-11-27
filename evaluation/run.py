#!/usr/bin/env python3
"""Offline evaluation of document retrieval, not generated answer correctness."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from retrieval import SearchIndex  # noqa: E402

HERE = Path(__file__).resolve().parent


def load_dataset(corpus_path=None, questions_path=None):
    with Path(corpus_path or HERE / 'corpus.json').open(encoding='utf-8') as file:
        documents = json.load(file)['documents']
    with Path(questions_path or HERE / 'questions.json').open(encoding='utf-8') as file:
        questions = json.load(file)['questions']
    doc_ids = [doc['id'] for doc in documents]
    query_ids = [question['id'] for question in questions]
    if len(set(doc_ids)) != len(doc_ids) or len(set(query_ids)) != len(query_ids):
        raise ValueError('Идентификаторы документов и вопросов должны быть уникальны.')
    for case in questions:
        if not case['question'].strip() or not set(case['relevant']).issubset(doc_ids):
            raise ValueError(f"Ошибка разметки вопроса {case['id']}.")
        if len(set(case['relevant'])) != len(case['relevant']):
            raise ValueError(f"Повтор источника в вопросе {case['id']}.")
    return documents, questions


def assess_case(case, hits):
    # Retrieval can return multiple passages from one document; evaluate document IDs.
    actual = list(dict.fromkeys(hit['document_id'] for hit in hits))
    expected = set(case['relevant'])
    retrieved = set(actual)
    correct = expected & retrieved
    return {
        'id': case['id'],
        'category': case['category'],
        'question': case['question'],
        'expected': sorted(expected),
        'returned': actual,
        'relevant_found': sorted(correct),
        'missed': sorted(expected - retrieved),
        'unexpected': sorted(retrieved - expected),
        # Undefined, rather than perfect, for a question with no relevant document.
        'precision': len(correct) / len(retrieved) if expected and retrieved else (0.0 if expected else None),
        'recall': len(correct) / len(expected) if expected else None,
        'hit': bool(correct) if expected else None,
        'top1_relevant': actual[0] in expected if expected and actual else (False if expected else None),
        'false_positive_unanswerable': bool(actual) if not expected else None,
        'exact_match': retrieved == expected,
    }


def evaluate(documents, questions, limit=5):
    if not 1 <= limit <= 20:
        raise ValueError('Число фрагментов должно быть от 1 до 20.')
    index = SearchIndex(documents)
    cases = [assess_case(case, index.search(case['question'], limit=limit)) for case in questions]
    positives = [case for case in cases if case['expected']]
    negatives = [case for case in cases if not case['expected']]
    tp = sum(len(case['relevant_found']) for case in positives)
    returned = sum(len(case['returned']) for case in positives)
    expected = sum(len(case['expected']) for case in positives)
    def mean(values):
        return sum(values) / len(values) if values else None
    by_category = {}
    for category in sorted({case['category'] for case in cases}):
        group = [case for case in cases if case['category'] == category]
        by_category[category] = {
            'total': len(group),
            'exact_match': sum(case['exact_match'] for case in group),
            'with_unexpected_results': sum(bool(case['unexpected']) for case in group),
            'with_missed_expected': sum(bool(case['missed']) for case in group),
        }
    return {
        'evaluation': 'Поиск документов по вымышленному набору, не оценка ответов модели',
        'limit_passages': limit,
        'documents': len(documents),
        'questions': len(cases),
        'answerable_questions': len(positives),
        'unanswerable_questions': len(negatives),
        'metrics': {
            'precision_macro_answerable': mean([case['precision'] for case in positives]),
            'recall_macro_answerable': mean([case['recall'] for case in positives]),
            'precision_micro_answerable': tp / returned if returned else None,
            'recall_micro_answerable': tp / expected if expected else None,
            'hit_rate_answerable': mean([case['hit'] for case in positives]),
            'top1_hit_rate_answerable': mean([case['top1_relevant'] for case in positives]),
            'false_positive_rate_unanswerable': mean([case['false_positive_unanswerable'] for case in negatives]),
            'exact_match_all': mean([case['exact_match'] for case in cases]),
        },
        'categories': by_category,
        'cases': cases,
    }


def percent(value):
    return 'н/д' if value is None else f'{value:.1%}'


def main():
    parser = argparse.ArgumentParser(description='Проверка локального поиска по вымышленным документам.')
    parser.add_argument('--corpus', type=Path, help='другой JSON-файл с вымышленными документами')
    parser.add_argument('--questions', type=Path, help='другой JSON-файл с разметкой вопросов')
    parser.add_argument('--json', action='store_true', help='вывести полный отчёт в JSON')
    parser.add_argument('--limit', type=int, default=5, help='максимум извлечённых фрагментов (по умолчанию 5)')
    parser.add_argument('--fail-on-mismatch', action='store_true', help='код 1, если хотя бы один результат не совпадает с разметкой')
    args = parser.parse_args()
    if bool(args.corpus) != bool(args.questions):
        parser.error('Укажите --corpus и --questions вместе.')
    docs, questions = load_dataset(args.corpus, args.questions)
    report = evaluate(docs, questions, args.limit)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        m = report['metrics']
        print(f"Документов: {report['documents']}; вопросов: {report['questions']} (с ответом: {report['answerable_questions']}, без ответа: {report['unanswerable_questions']}).")
        print('Это оценка поиска источников на маленьком вымышленном наборе, не качества ответа модели.')
        print(f"Precision (с ответом, macro): {percent(m['precision_macro_answerable'])}; recall (с ответом, macro): {percent(m['recall_macro_answerable'])}.")
        print(f"Хотя бы один подходящий документ: {percent(m['hit_rate_answerable'])}; первый результат подходит: {percent(m['top1_hit_rate_answerable'])}.")
        print(f"Найдено что-либо при отсутствии ответа: {percent(m['false_positive_rate_unanswerable'])}; полное совпадение с разметкой: {percent(m['exact_match_all'])}.")
        print('\nОшибки и неполные совпадения:')
        for case in report['cases']:
            if not case['exact_match']:
                print(f"  {case['id']} [{case['category']}] {case['question']}")
                print(f"    ожидалось: {', '.join(case['expected']) or 'ничего'}; найдено: {', '.join(case['returned']) or 'ничего'}")
    return 1 if args.fail_on_mismatch and not all(case['exact_match'] for case in report['cases']) else 0


if __name__ == '__main__':
    sys.exit(main())
