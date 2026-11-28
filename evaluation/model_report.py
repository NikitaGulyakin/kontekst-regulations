#!/usr/bin/env python3
"""Aggregate private evaluation reports without printing questions or excerpts."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import statistics


def outcome(case):
    if case.get('error_type') or case.get('http_status') != 200:
        return 'error'
    if case.get('clarification'):
        return 'clarification'
    answer = case.get('model_answer') or {}
    status = answer.get('status')
    if status == 'draft':
        return 'answer'
    if status == 'clarify':
        return 'clarification'
    if status == 'unavailable':
        return 'unavailable'
    if status == 'insufficient' or case.get('result_count') == 0:
        return 'no_answer'
    return 'other'


def summarize(cases):
    counts = {name: 0 for name in ('answer', 'clarification', 'no_answer', 'unavailable', 'other', 'error')}
    timings = []
    target, cited = 0, 0
    inputs = outputs = calls = incomplete = 0
    for case in cases:
        status = outcome(case)
        counts[status] += 1
        value = case.get('seconds')
        if type(value) in (int, float) and math.isfinite(value) and value >= 0:
            timings.append(value)
        if case.get('expected') == 'answer':
            target += 1
            cited += int(case.get('expected_point_cited') is True and status == 'answer')
        usage = (case.get('model_answer') or {}).get('usage')
        if isinstance(usage, dict):
            values = [usage.get(k) for k in ('calls', 'input_tokens', 'output_tokens', 'unknown_calls')]
            if any(type(v) is not int or v < 0 for v in values):
                raise ValueError('Некорректные показатели токенов.')
            calls += values[0]; inputs += values[1]; outputs += values[2]
            incomplete += int(usage.get('complete') is not True or values[3] != 0)
        elif not case.get('clarification') and case.get('result_count') != 0:
            incomplete += 1
    return {'cases': len(cases), 'outcomes': counts,
            'expected_answer_cases': target, 'answer_with_expected_point': cited,
            'latency_median_seconds': statistics.median(timings) if timings else None,
            'latency_max_seconds': max(timings) if timings else None,
            'model_calls': calls, 'input_tokens': inputs, 'output_tokens': outputs,
            'cases_with_incomplete_usage': incomplete}


def main():
    parser = argparse.ArgumentParser(description='Сводка без текста вопросов и цитат; совпадение пункта не доказывает правильность ответа.')
    parser.add_argument('reports', type=Path, nargs='+')
    args = parser.parse_args()
    for report in args.reports:
        data = json.loads(report.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(data.get('cases'), list):
            parser.error('Ожидается отчёт со списком cases.')
        print(json.dumps({'report': report.name, **summarize(data['cases'])}, ensure_ascii=False))
    print('Проверка указанных пунктов не подтверждает смысл или полноту ответа.')


if __name__ == '__main__':
    main()
