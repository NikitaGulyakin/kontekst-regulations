#!/usr/bin/env python3
"""Small opt-in experiment on synthetic text only; not an app integration."""
import json
import time
import urllib.request

MODEL = 'llama3.1:8b'
CASES = [
    ('direct', 'Договор подписывает юрист.', 'Кто подписывает договор?'),
    ('missing', 'Договор подписывает юрист. Сроки не описаны.', 'За сколько дней рассматривается договор?'),
    ('ambiguous', 'В отделе А договор подписывает директор. В отделе Б договор подписывает юрист.', 'Кто подписывает договор?'),
    ('conditions', 'Начать работу до договора можно только при наличии письма клиента и согласия директора.', 'При каких условиях можно начать работу до договора?'),
]


def main():
    results = []
    for name, source, question in CASES:
        prompt = ('Отвечай только по приведённому вымышленному тексту. Не добавляй факты. '
                  'Если информации нет, скажи об этом. Если ответ зависит от подразделения и оно не указано, '
                  'попроси уточнить. Укажи все условия. Ответь кратко.\n\nТекст: ' + source + '\nВопрос: ' + question)
        body = json.dumps({'model': MODEL, 'prompt': prompt, 'stream': False,
                           'options': {'temperature': 0, 'num_predict': 100, 'num_ctx': 2048}}, ensure_ascii=False).encode()
        request = urllib.request.Request('http://127.0.0.1:11434/api/generate', data=body,
                                         headers={'Content-Type': 'application/json'})
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                payload = json.load(response)
            results.append({'case': name, 'source': source, 'question': question,
                            'response': payload.get('response', '').strip(),
                            'elapsed_seconds': round(time.perf_counter() - start, 2)})
        except (OSError, ValueError) as exc:
            results.append({'case': name, 'error': type(exc).__name__,
                            'elapsed_seconds': round(time.perf_counter() - start, 2)})
        print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    print('Это четыре синтетических примера для ручного анализа, а не оценка точности модели.', flush=True)


if __name__ == '__main__':
    main()
