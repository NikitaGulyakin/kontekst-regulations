#!/usr/bin/env python3
"""Offline exact-evidence retrieval evaluation (no LLM, no external services)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from retrieval import SearchIndex

HERE = Path(__file__).resolve().parent


def normalise(text):
    return ' '.join(text.casefold().replace('ё', 'е').split())


def load_dataset(path=None):
    with Path(path or HERE / 'passage_data.json').open(encoding='utf-8') as fh:
        data = json.load(fh)
    documents, questions = data['documents'], data['questions']
    by_id = {d['id']: d for d in documents}
    if len(by_id) != len(documents) or len({q['id'] for q in questions}) != len(questions):
        raise ValueError('Повторяющийся идентификатор документа или вопроса.')
    for case in questions:
        if not case.get('question', '').strip() or not isinstance(case.get('evidence'), list):
            raise ValueError(f"Некорректный вопрос: {case.get('id')}")
        seen = set()
        for evidence in case['evidence']:
            doc_id, quote = evidence.get('document_id'), evidence.get('text', '')
            if not quote.strip() or doc_id not in by_id or normalise(quote) not in normalise(by_id[doc_id]['text']):
                raise ValueError(f"Опорная цитата не найдена в источнике: {case['id']}")
            marker = (doc_id, normalise(quote))
            if marker in seen:
                raise ValueError(f"Повтор опорной цитаты: {case['id']}")
            seen.add(marker)
    return documents, questions


def _text(hit, context):
    if not context:
        return hit.get('text', '')
    neighbors = hit.get('context') or {}
    return ' '.join((neighbors.get('before', ''), hit.get('text', ''), neighbors.get('after', '')))


def assess_case(case, hits):
    evidences = case['evidence']
    def rank(evidence, expanded=False):
        quote = normalise(evidence['text'])
        for number, hit in enumerate(hits, 1):
            if hit['document_id'] == evidence['document_id'] and quote in normalise(_text(hit, expanded)):
                return number
        return None
    strict = [rank(e) for e in evidences]
    expanded = [rank(e, True) for e in evidences]
    returned_docs = list(dict.fromkeys(hit['document_id'] for hit in hits))
    expected_docs = {e['document_id'] for e in evidences}
    found_ranks = [r for r in strict if r is not None]
    context_ranks = [r for r in expanded if r is not None]
    # Empty evidence means no annotated answer, not a guarantee every possible
    # unannotated statement in every source is irrelevant.
    return {
        'id': case['id'], 'category': case.get('category', ''), 'question': case['question'],
        'expected_evidence': evidences, 'returned_docs': returned_docs,
        'document_hit': bool(expected_docs.intersection(returned_docs)) if evidences else None,
        'evidence_ranks': strict, 'context_ranks': expanded,
        'evidence_hit': bool(found_ranks) if evidences else None,
        'context_hit': bool(context_ranks) if evidences else None,
        'evidence_recall': sum(r is not None for r in strict) / len(strict) if strict else None,
        'context_recall': sum(r is not None for r in expanded) / len(expanded) if expanded else None,
        'top1_evidence_hit': 1 in strict if evidences else None,
        'reciprocal_rank': 1 / min(found_ranks) if found_ranks else (0.0 if evidences else None),
        'all_evidence_found': all(r is not None for r in strict) if evidences else None,
        'unanswerable_has_results': bool(hits) if not evidences else None,
    }


def evaluate(documents, questions, limit=5):
    if not 1 <= limit <= 20:
        raise ValueError('Число фрагментов должно быть от 1 до 20.')
    index = SearchIndex(documents)
    cases = [assess_case(case, index.search(case['question'], limit=limit)) for case in questions]
    positives = [c for c in cases if c['expected_evidence']]
    negatives = [c for c in cases if not c['expected_evidence']]
    def mean(values):
        return sum(values) / len(values) if values else None
    metrics = {
        'document_hit_rate': mean([c['document_hit'] for c in positives]),
        'strict_evidence_hit_rate': mean([c['evidence_hit'] for c in positives]),
        'strict_evidence_top1_rate': mean([c['top1_evidence_hit'] for c in positives]),
        'strict_evidence_recall_macro': mean([c['evidence_recall'] for c in positives]),
        'strict_all_evidence_rate': mean([c['all_evidence_found'] for c in positives]),
        'strict_mrr': mean([c['reciprocal_rank'] for c in positives]),
        'context_evidence_hit_rate': mean([c['context_hit'] for c in positives]),
        'context_evidence_recall_macro': mean([c['context_recall'] for c in positives]),
        'unanswerable_has_results_rate': mean([c['unanswerable_has_results'] for c in negatives]),
        'document_hit_but_no_evidence': sum(c['document_hit'] and not c['evidence_hit'] for c in positives),
    }
    return {'limit': limit, 'documents': len(documents), 'questions': len(cases), 'answerable': len(positives),
            'unanswerable': len(negatives), 'metrics': metrics, 'cases': cases}


def main():
    parser = argparse.ArgumentParser(description='Локальная проверка полноты опорных фрагментов.')
    parser.add_argument('--dataset', type=Path)
    parser.add_argument('--limit', type=int, default=5)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args()
    docs, questions = load_dataset(args.dataset)
    report = evaluate(docs, questions, args.limit)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    def pct(value):
        return 'н/д' if value is None else f'{value:.1%}'
    m = report['metrics']
    print(f"Документов: {report['documents']}; вопросов: {report['questions']} (с цитатой: {report['answerable']}, без ответа: {report['unanswerable']}); k={args.limit}.")
    print('Проверяются только заранее размеченные точные выдержки; это не оценка правильности ответа.')
    print(f"Найден документ: {pct(m['document_hit_rate'])}; точная выдержка: {pct(m['strict_evidence_hit_rate'])}; в первом фрагменте: {pct(m['strict_evidence_top1_rate'])}; с соседним контекстом: {pct(m['context_evidence_hit_rate'])}.")
    print(f"Полнота цитат (macro): {pct(m['strict_evidence_recall_macro'])}; все цитаты: {pct(m['strict_all_evidence_rate'])}; MRR: {pct(m['strict_mrr'])}.")
    print(f"Документ найден, но цитата не показана: {m['document_hit_but_no_evidence']}; выдача при вопросе без ответа: {pct(m['unanswerable_has_results_rate'])}.")
    for case in report['cases']:
        if (case['expected_evidence'] and not case['all_evidence_found']) or case['unanswerable_has_results']:
            print(f"  {case['id']} [{case['category']}] {case['question']}: фрагменты {case['evidence_ranks']}, документы {case['returned_docs'] or 'нет'}")


if __name__ == '__main__':
    main()
