import unittest

from app import Handler, missing_question_subject


class SupportRoutingTests(unittest.TestCase):
    def test_incomplete_messages_have_a_visible_support_destination(self):
        for question in ('!!??', 'Это где у них?', '<Введите ваш вопрос>', 'яяяяяяяя…'):
            with self.subTest(question=question):
                data = Handler._search_payload(question, [{'text':'Случайное совпадение'}], True, 'all')
                self.assertEqual(data['model_answer']['status'],'support')
                self.assertIn('службу поддержки',data['model_answer']['message'])
                self.assertFalse(data['results'])
                self.assertNotIn('answer',data)
                self.assertNotIn('clarification',data)

    def test_short_meaningful_queries_can_use_normal_search(self):
        for question in ('ТКП?', 'RFI', 'Что такое КСУП?', 'Кто назначает РП?', 'п. 2.4', 'Что делать с ТЗ?'):
            with self.subTest(question=question):
                self.assertFalse(missing_question_subject(question))

    def test_clear_corpus_gap_is_distinct_from_malformed_input(self):
        data = Handler._search_payload('Какой срок ответа службы качества?', [], False, 'all')
        Handler._add_model_answer(data, 'Какой срок ответа службы качества?')
        self.assertEqual(data['model_answer']['status'],'insufficient')
