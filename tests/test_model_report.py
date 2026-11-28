import unittest

from evaluation.model_report import outcome, summarize


class ModelReportTests(unittest.TestCase):
    def test_clarification_does_not_count_as_answer_with_expected_point(self):
        data = [{'http_status': 200, 'expected': 'answer', 'clarification': {'type': 'department'},
                 'expected_point_cited': True, 'seconds': 1}]
        result = summarize(data)
        self.assertEqual(result['answer_with_expected_point'], 0)
        self.assertEqual(result['outcomes']['clarification'], 1)
        self.assertEqual(result['cases_with_incomplete_usage'], 0)

    def test_incomplete_usage_and_failures_are_visible(self):
        data = [{'error_type': 'TimeoutError', 'seconds': 60},
                {'http_status': 200, 'result_count': 1, 'seconds': 4,
                 'model_answer': {'status': 'draft', 'usage': {'calls': 1, 'input_tokens': 8,
                     'output_tokens': 0, 'unknown_calls': 1, 'complete': False}}}]
        result = summarize(data)
        self.assertEqual(result['outcomes']['error'], 1)
        self.assertEqual(result['cases_with_incomplete_usage'], 2)
        self.assertEqual(result['input_tokens'], 8)
        self.assertEqual(result['latency_max_seconds'], 60)

    def test_unknown_result_is_not_an_answer(self):
        self.assertEqual(outcome({'http_status': 200, 'result_count': 1, 'model_answer': {}}), 'other')
        self.assertEqual(outcome({'http_status': 200, 'result_count': 1,
                                  'model_answer': {'status': 'unavailable'}}), 'unavailable')


if __name__ == '__main__':
    unittest.main()
