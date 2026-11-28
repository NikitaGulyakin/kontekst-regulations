import unittest

from local_model import collect_evidence, draft_request, preserves_known_qualifiers


class ClaimEvidenceTests(unittest.TestCase):
    def assert_verdict(self, quote, answer, expected):
        claims = [{'text': answer, 'references': [{'quote': quote}]}]
        self.assertEqual(preserves_known_qualifiers(claims), expected)

    def test_nonparticipation_requires_support_about_the_named_actor(self):
        quote = '2.1. АП оформляет заявку. Юрист не участвует в проверке.'
        self.assert_verdict(quote, 'Директор не участвует в проверке.', False)
        self.assert_verdict(quote, 'Юрист не участвует в проверке.', True)
        self.assert_verdict(quote, 'АП оформляет заявку.', True)

    def test_generator_can_tell_apart_identical_numbers_in_different_documents(self):
        hits = []
        for title, actor in [('Утренний регламент', 'АП'), ('Вечерний регламент', 'РП')]:
            quote = f'2.1. {actor} оформляет заявку.'
            hits.append({'title': title, 'text': quote, 'citations': [{'number': '2.1', 'quote': quote}]})
        evidence = collect_evidence(hits)
        prompt, schema, _ = draft_request('Кто оформляет заявку?', evidence, results=hits)
        self.assertIn('E1 (документ "Утренний регламент", п. 2.1)', prompt)
        self.assertIn('E2 (документ "Вечерний регламент", п. 2.1)', prompt)
        outcomes = {branch['properties']['status']['enum'][0]: branch for branch in schema['oneOf']}
        self.assertEqual(set(outcomes['insufficient']['properties']), {'status'})
        self.assertNotIn('claims', outcomes['clarify']['properties'])
        self.assertNotIn('clarification', outcomes['answer']['properties'])
        self.assertEqual(outcomes['answer']['properties']['claims']['items']['properties']['evidence_ids']['items']['enum'],
                         ['E1', 'E2'])

    def test_document_department_cannot_replace_the_recipient_for_rework(self):
        quote = '3.2. Если пакет неполон, архитектор возвращает заявку TPS на доработку.'
        self.assert_verdict(quote, 'Архитектор возвращает заявку Технической дирекции на доработку.', False)
        self.assert_verdict(quote, 'Архитектор возвращает заявку TPS на доработку.', True)

    def test_waived_requirement_cannot_be_presented_as_unconditional(self):
        quote = '2.1. Оценку должны предоставить в течение недели. Если проект отложен, оценка не запрашивается.'
        self.assert_verdict(quote, 'Оценку должны предоставить в течение недели.', False)
        self.assert_verdict(quote, quote, True)

    def test_repeated_question_is_not_a_supported_claim(self):
        quote = '2.1. Работу принимает руководитель проекта.'
        self.assert_verdict(quote, 'Кто принимает работу?', False)
        self.assert_verdict(quote, 'Работу принимает руководитель проекта.', True)

    def test_roles_in_same_paragraph_cannot_swap_tasks(self):
        quote = '3.2. РП согласует заявку, АП регистрирует заявку.'
        self.assert_verdict(quote, 'АП согласует заявку.', False)
        self.assert_verdict(quote, 'АП регистрирует заявку.', True)

    def test_duration_value_and_unit_must_come_from_body(self):
        quote = '7.2. На согласование выделено 3 рабочих дня.'
        for duration in ('7 рабочих дней', '3 рабочих часа', '3 календарных дня'):
            with self.subTest(duration=duration):
                self.assert_verdict(quote, 'На согласование выделено ' + duration + '.', False)
        self.assert_verdict(quote, 'Срок согласования составляет 3 рабочих дня.', True)

    def test_claim_cannot_drop_exception_or_reverse_ban(self):
        quote = '5.1. Начинать работы запрещается. Исключением является согласование директора.'
        self.assert_verdict(quote, 'Начинать работы запрещается.', False)
        self.assert_verdict(quote, 'Можно начинать работы. Исключением является согласование директора.', False)
        self.assert_verdict(quote, quote, True)

    def test_explicit_permission_is_preserved_with_its_condition(self):
        quote = '8.1. Начинать работы запрещается. По решению директора допускается начать подготовку.'
        self.assert_verdict(quote, 'По решению директора допускается начать подготовку.', True)
        self.assert_verdict(quote, 'Допускается начать подготовку.', False)
