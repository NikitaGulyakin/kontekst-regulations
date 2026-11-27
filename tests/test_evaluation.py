import unittest
from pathlib import Path

from evaluation.run import assess_case, evaluate, load_dataset


class RetrievalEvaluationTests(unittest.TestCase):
    def test_fixture_is_consistent_and_contains_all_categories(self):
        docs, questions = load_dataset()
        self.assertGreaterEqual(len(questions), 25)
        self.assertGreaterEqual(len(docs), 5)
        self.assertTrue(any(not q['relevant'] for q in questions))
        self.assertTrue(any(len(q['relevant']) > 1 for q in questions))
        self.assertTrue(any(q['category'] == 'synonyms' for q in questions))

    def test_holdout_has_new_corpus_and_unanswerable_questions(self):
        folder = Path(__file__).resolve().parent.parent / 'evaluation'
        docs, questions = load_dataset(folder / 'holdout_corpus.json', folder / 'holdout_questions.json')
        original_docs, _ = load_dataset()
        self.assertTrue({item['id'] for item in docs}.isdisjoint(item['id'] for item in original_docs))
        self.assertGreaterEqual(len(questions), 15)
        self.assertTrue(any(not question['relevant'] for question in questions))
        self.assertTrue(any(question['category'] == 'synonyms' for question in questions))
        self.assertTrue(any(question['category'] == 'unanswerable_action' for question in questions))

    def test_document_deduplication_and_precision(self):
        case = {'id': 'one', 'category': 'test', 'question': 'q', 'relevant': ['a', 'b']}
        hits = [{'document_id': 'a'}, {'document_id': 'a'}, {'document_id': 'c'}]
        result = assess_case(case, hits)
        self.assertEqual(result['returned'], ['a', 'c'])
        self.assertEqual(result['precision'], 0.5)
        self.assertEqual(result['recall'], 0.5)
        self.assertEqual(result['missed'], ['b'])
        self.assertEqual(result['unexpected'], ['c'])
        self.assertTrue(result['top1_relevant'])

    def test_unanswerable_is_measured_separately(self):
        case = {'id': 'none', 'category': 'test', 'question': 'q', 'relevant': []}
        result = assess_case(case, [{'document_id': 'x'}])
        self.assertIsNone(result['precision'])
        self.assertIsNone(result['recall'])
        self.assertTrue(result['false_positive_unanswerable'])
        self.assertFalse(result['exact_match'])
        self.assertTrue(assess_case(case, [])['exact_match'])

    def test_empty_retrieval_for_answerable(self):
        case = {'id': 'missing', 'category': 'test', 'question': 'q', 'relevant': ['x']}
        result = assess_case(case, [])
        self.assertEqual(result['precision'], 0)
        self.assertEqual(result['recall'], 0)
        self.assertFalse(result['hit'])

    def test_report_counts_and_limits(self):
        docs = [{'id': 'a', 'name': 'a', 'text': 'Агентский договор подписывает директор.'}]
        cases = [
            {'id': 'yes', 'category': 'test', 'question': 'Кто подписывает агентский договор?', 'relevant': ['a']},
            {'id': 'no', 'category': 'test', 'question': 'Квантовый реактор', 'relevant': []},
        ]
        report = evaluate(docs, cases)
        self.assertEqual(report['questions'], 2)
        self.assertEqual(report['metrics']['recall_micro_answerable'], 1.0)
        self.assertEqual(report['metrics']['false_positive_rate_unanswerable'], 0.0)
        with self.assertRaises(ValueError):
            evaluate(docs, cases, limit=21)


if __name__ == '__main__':
    unittest.main()
