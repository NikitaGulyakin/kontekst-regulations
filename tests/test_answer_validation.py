import unittest
from answer_validation import validate_answer, source_status_warnings


class AnswerCitationValidationTests(unittest.TestCase):
    def test_valid_citation(self):
        self.assertEqual(validate_answer('Подписывает директор [1].', 2), [])

    def test_missing_citations(self):
        self.assertTrue(validate_answer('Подписывает директор.', 1))

    def test_out_of_range_and_zero(self):
        self.assertTrue(validate_answer('Источники [0] и [3].', 2))

    def test_does_not_claim_correctness(self):
        self.assertEqual(validate_answer('Неправильное утверждение [1].', 1), [])


    def test_warns_only_about_sources_actually_cited(self):
        sources = [
            {'status': 'outdated'},
            {'status': 'current', 'effective_until': '2020-01-01'},
            {'status': 'unknown'},
            {'status': 'current', 'effective_from': '2030-01-01'},
            {'status': 'current', 'effective_from': '2020-01-01', 'effective_until': '2030-01-01'},
        ]
        warnings = source_status_warnings('По регламенту [2] и [3].', sources, '2026-01-01')
        self.assertEqual(len(warnings), 2)
        self.assertIn('[2]', warnings[0])
        self.assertIn('[3]', warnings[1])
        self.assertFalse(source_status_warnings('Действует [5].', sources, '2026-01-01'))
        self.assertIn('не вступил', source_status_warnings('Текст [4].', sources, '2026-01-01')[0])



if __name__ == '__main__':
    unittest.main()
