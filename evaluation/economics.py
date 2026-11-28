#!/usr/bin/env python3
"""Estimate provider-token equivalent from locally measured, aggregate usage.

This does not call a provider, save prompts, or estimate GPU infrastructure.
"""
from __future__ import annotations
import argparse
from datetime import date
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path


def summarize(cases, *, model, input_price, output_price, monthly_requests=None):
    if input_price < 0 or output_price < 0 or not input_price.is_finite() or not output_price.is_finite():
        raise ValueError('Prices must be finite, nonnegative values.')
    if monthly_requests is not None and monthly_requests < 0:
        raise ValueError('Monthly request count must be nonnegative.')
    inputs = outputs = calls = unknown = 0
    for case in cases:
        answer = case.get('model_answer') or {}
        usage = answer.get('usage')
        if not isinstance(usage, dict):
            # The API bypasses the model when it requests a department or
            # retrieves nothing. Other missing metrics are unknown, not zero.
            if case.get('clarification') or case.get('result_count') == 0:
                continue
            unknown += 1
            continue
        if usage.get('model') != model:
            raise ValueError('Measured model does not match the specified provider model.')
        values = [usage.get(k) for k in ('calls','input_tokens','output_tokens','unknown_calls')]
        if any(type(value) is not int or value < 0 for value in values):
            raise ValueError('Invalid usage counters.')
        calls += values[0]
        inputs += values[1]
        outputs += values[2]
        if usage.get('complete') is not True or values[3] != 0:
            unknown += 1
    lower_bound = (Decimal(inputs)*input_price + Decimal(outputs)*output_price) / Decimal(1_000_000)
    complete = unknown == 0
    projection = (lower_bound * Decimal(monthly_requests) / Decimal(len(cases))
                  if complete and monthly_requests is not None and cases else None)
    return {'questions':len(cases), 'model_calls':calls, 'input_tokens_reported':inputs,
            'output_tokens_reported':outputs, 'questions_with_incomplete_usage':unknown,
            'complete':complete, 'known_token_cost':str(lower_bound),
            'total_cost':str(lower_bound) if complete else None,
            'monthly_projection':str(projection) if projection is not None else None}


def summarize_daily(data, *, model, input_price, output_price, monthly_requests=None):
    if data.get('enabled') is not True or not isinstance(data.get('items'), list):
        raise ValueError('Daily metrics are disabled or malformed.')
    if input_price < 0 or output_price < 0 or not input_price.is_finite() or not output_price.is_finite():
        raise ValueError('Prices must be finite, nonnegative values.')
    if monthly_requests is not None and monthly_requests < 0:
        raise ValueError('Monthly request count must be nonnegative.')
    requests = calls = inputs = outputs = incomplete = 0
    for row in data['items']:
        if not isinstance(row, dict) or row.get('model') not in (model, 'none'):
            raise ValueError('Daily data contains another model; filter it before calculating.')
        keys = ('requests','calls','input_tokens','output_tokens','unknown_calls','incomplete_requests')
        if any(type(row.get(k)) is not int or row[k] < 0 for k in keys):
            raise ValueError('Invalid daily counters.')
        if row['model'] == 'none' and any(row[k] for k in ('calls','input_tokens','output_tokens','unknown_calls')):
            raise ValueError('Unexpected tokens in a no-model row.')
        requests += row['requests']; calls += row['calls']
        inputs += row['input_tokens']; outputs += row['output_tokens']
        incomplete += row['incomplete_requests']
        if row['unknown_calls'] and not row['incomplete_requests']:
            incomplete += 1
    truncated = data.get('truncated') is not False
    known = (Decimal(inputs)*input_price + Decimal(outputs)*output_price) / Decimal(1_000_000)
    complete = incomplete == 0 and not truncated
    projection = (known * Decimal(monthly_requests) / Decimal(requests)
                  if complete and monthly_requests is not None and requests else None)
    return {'questions':requests, 'model_calls':calls, 'input_tokens_reported':inputs,
            'output_tokens_reported':outputs, 'questions_with_incomplete_usage':incomplete,
            'complete':complete, 'truncated':truncated, 'known_token_cost':str(known), 'total_cost':str(known) if complete else None,
            'monthly_projection':str(projection) if projection is not None else None}


def main():
    parser = argparse.ArgumentParser(description='Расчёт по учтённым токенам; данные не отправляются провайдеру')
    parser.add_argument('report', type=Path)
    parser.add_argument('--local-model', required=True)
    parser.add_argument('--provider-model', required=True)
    parser.add_argument('--input-price', type=Decimal, required=True, help='цена за 1 млн входных токенов')
    parser.add_argument('--output-price', type=Decimal, required=True, help='цена за 1 млн выходных токенов')
    parser.add_argument('--currency', required=True)
    parser.add_argument('--price-source', required=True)
    parser.add_argument('--price-date', required=True, type=date.fromisoformat)
    parser.add_argument('--monthly-requests', type=int)
    args = parser.parse_args()
    if args.local_model.replace(':','-') != args.provider_model:
        parser.error('Укажите тот же идентификатор модели поставщика, что и у локальных весов.')
    data = json.loads(args.report.read_text(encoding='utf-8'))
    try:
        if 'cases' in data:
            summary = summarize(data['cases'], model=args.local_model, input_price=args.input_price,
                                output_price=args.output_price, monthly_requests=args.monthly_requests)
        else:
            summary = summarize_daily(data, model=args.local_model, input_price=args.input_price,
                                      output_price=args.output_price, monthly_requests=args.monthly_requests)
    except (ValueError, KeyError, TypeError, InvalidOperation) as exc:
        parser.error(str(exc))
    summary.update({'local_model':args.local_model,'provider_model':args.provider_model,
                    'currency':args.currency,'price_per_million_input':str(args.input_price),
                    'price_per_million_output':str(args.output_price),
                    'price_source':args.price_source,'price_date':args.price_date.isoformat(),
                    'note':'Эквивалент API, не стоимость локальной инфраструктуры. При неполном учёте итог не рассчитывается; различия токенизации, кэширования и тарифных ступеней требуют проверки.'})
    print(json.dumps(summary,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
