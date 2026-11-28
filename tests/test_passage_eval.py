import unittest
from evaluation.passage_eval import assess_case, evaluate, load_dataset


class PassageEvaluationTests(unittest.TestCase):
    def test_same_document_is_not_evidence(self):
        case = {'id':'q', 'question':'Кто?', 'evidence':[{'document_id':'d','text':'Нужное предложение.'}]}
        hits = [{'document_id':'d','text':'Другое предложение.'}]
        result = assess_case(case, hits)
        self.assertTrue(result['document_hit'])
        self.assertFalse(result['evidence_hit'])
        self.assertEqual(result['evidence_recall'], 0)

    def test_context_report_is_separate_from_strict_excerpt(self):
        case = {'id':'q', 'question':'Кто?', 'evidence':[{'document_id':'d','text':'Нужное предложение.'}]}
        hits = [{'document_id':'d','text':'Основной текст.', 'context':{'before':'Нужное предложение.', 'after':''}}]
        result = assess_case(case, hits)
        self.assertFalse(result['evidence_hit'])
        self.assertTrue(result['context_hit'])
        self.assertEqual(result['evidence_ranks'], [None])
        self.assertEqual(result['context_ranks'], [1])

    def test_different_document_cannot_satisfy_the_quote(self):
        case = {'id':'q', 'question':'Кто?', 'evidence':[{'document_id':'right','text':'Текст.'}]}
        hits = [{'document_id':'wrong', 'text':'Текст.', 'context':{'before':'Текст.', 'after':''}}]
        self.assertFalse(assess_case(case, hits)['context_hit'])

    def test_recall_multiple_evidence_and_rank(self):
        case = {'id':'q', 'question':'Кто?', 'evidence':[{'document_id':'one','text':'Альфа.'},{'document_id':'two','text':'Бета.'}]}
        hits = [{'document_id':'none','text':'Бета.'},{'document_id':'two','text':'Бета.'}]
        result = assess_case(case, hits)
        self.assertEqual(result['evidence_recall'], .5)
        self.assertEqual(result['reciprocal_rank'], .5)
        self.assertFalse(result['all_evidence_found'])

    def test_negative_does_not_assume_absent_evidence_is_true(self):
        case = {'id':'q', 'question':'Вопрос', 'evidence':[]}
        self.assertTrue(assess_case(case,[{'document_id':'x','text':'текст'}])['unanswerable_has_results'])
        self.assertFalse(assess_case(case,[])['unanswerable_has_results'])
        self.assertIsNone(assess_case(case,[])['evidence_recall'])

    def test_fixture_well_formed_and_evaluation_runs(self):
        docs, questions = load_dataset()
        self.assertGreaterEqual(len(docs), 5)
        self.assertGreaterEqual(len(questions), 20)
        self.assertTrue(any(not q['evidence'] for q in questions))
        self.assertTrue(any(len(q['evidence']) > 1 for q in questions))
        report = evaluate(docs, questions)
        self.assertEqual(report['questions'], len(questions))
        self.assertGreater(report['answerable'], 0)
        self.assertGreater(report['unanswerable'], 0)
        self.assertGreaterEqual(report['metrics']['strict_evidence_hit_rate'], 0)

    def test_whitespace_and_yo_are_normalised(self):
        case = {'id':'q', 'question':'Вопрос', 'evidence':[{'document_id':'d','text':'Оплатить счёт вовремя.'}]}
        self.assertTrue(assess_case(case, [{'document_id':'d','text':'ОПЛАТИТЬ СЧЕТ\nвовремя.'}])['evidence_hit'])


if __name__ == '__main__':
    unittest.main()
