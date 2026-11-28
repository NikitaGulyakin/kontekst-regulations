import importlib.util
from pathlib import Path
import unittest

MODULE = Path(__file__).resolve().parents[1] / 'evaluation' / 'large_scale_test.py'
spec = importlib.util.spec_from_file_location('large_scale_test', MODULE)
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


class LargeScaleTestGeneratorTests(unittest.TestCase):
    def test_generates_reproducible_unique_cases_from_four_sources(self):
        rows = []
        for doc, letter in enumerate('абвг'):
            paragraphs = []
            for i in range(45):
                unique = chr(ord('а') + i // 30) + chr(ord('а') + i % 30)
                paragraphs.append(f'1.{i + 1}. Маркергруппы{letter} маркерпункта{unique} уникальная информация описывает процедуру согласования документов. '
                                  'Ответственный сотрудник проверяет условия договора перед дальнейшим рассмотрением.')
            rows.append({'id': str(doc), 'name': f'doc{doc}.txt', 'title': f'Документ {doc}',
                         'text': '\n\n'.join(paragraphs), 'source_url': ''})
        cases = benchmark.generate_cases(rows)
        self.assertEqual(len(cases), 1000)
        self.assertEqual(len({benchmark.norm(case['question']) for case in cases}), 1000)
        self.assertEqual(cases, benchmark.generate_cases(rows))
        self.assertEqual(sum('expected_quote' in case for case in cases), 800)
        self.assertEqual(sum(case['category'] == 'invented_marker' for case in cases), 100)
        self.assertEqual(sum(case['category'] == 'ambiguous_candidate' for case in cases), 100)
        docs = {row['id']: row['text'] for row in rows}
        for case in cases:
            if 'expected_quote' in case:
                self.assertIn(benchmark.norm(case['expected_quote']), benchmark.norm(docs[case['expected_id']]))

    def test_typo_is_deterministic_and_preserves_length(self):
        source = 'Ответственный проверяет документ'
        changed = benchmark.typo(source)
        self.assertNotEqual(changed, source)
        self.assertEqual(len(changed), len(source))
        self.assertEqual(changed, benchmark.typo(source))


if __name__ == '__main__':
    unittest.main()
