import unittest

from app import Handler, filter_requested_contact
from retrieval import SearchIndex, asks_calendar_intake, requests_email_address, requested_contact_field


def search_index(*texts):
    return SearchIndex([{'id':str(i), 'name':str(i), 'text':text} for i, text in enumerate(texts)])


class ContactAndTimingTests(unittest.TestCase):
    def test_inverted_and_active_role_queries_still_require_the_same_task_and_actor(self):
        docs = ['1.1. За закрытие проекта в учётных системах отвечает РП.',
                '8.3. За закрытие проекта в учетных системах отвечает Руководитель проекта.']
        query = 'Какой сотрудник должен закрыть проект в системе учета?'
        self.assertEqual(len(search_index(*docs).shared_assignment(query)), 2)
        self.assertFalse(search_index(*docs, '2.1. За закрытие проекта в учетных системах отвечает АП.').shared_assignment(query))
        for other in ('Кто закрывает проект в системе резервирования?', 'Кто закрывает проект в системе учёта при отказе заказчика?'):
            self.assertFalse(search_index(*docs).shared_assignment(other))

    def test_missing_email_routes_to_quality_and_preserves_filters(self):
        for question in ('Какая почта у руководителя проекта?', 'Укажите e-mail ответственного.', 'Какой личный e-mail у РП?', 'На какой электронный адрес писать РП?'):
            self.assertTrue(requests_email_address(question))
            data=Handler._search_payload(question, [], True, 'technical')
            self.assertEqual(data['model_answer']['route'],'quality')
            self.assertIn('службу качества',data['model_answer']['message'])
            self.assertNotIn('clarification',data)
        self.assertFalse(requests_email_address('Кто подписывает договор, полученный по электронной почте?'))
        self.assertFalse(search_index('1.1. За этап отвечает РП.').has_email_address)
        self.assertTrue(search_index('1.1. Электронный адрес РП — owner@example.org.').has_email_address)

    def test_contact_fallback_requires_evidence_in_the_document(self):
        question = 'Каков почтовый индекс домашнего адреса автора пункта 2.4?'
        self.assertEqual(requested_contact_field(question), 'postcode')
        self.assertNotIn('postcode', search_index('2.4. АМ составляет протокол.').contact_fields)
        for text in ('2.4. Почтовый индекс 101000.', '2.4. Индекс не публикуется.'):
            self.assertIn('postcode', search_index(text).contact_fields)
            self.assertEqual(filter_requested_contact(question,[{'text':text}]), [{'text':text}])
        self.assertEqual(filter_requested_contact(question,[{'text':'2.4. АМ составляет протокол.'}]), [])
        self.assertIsNone(requested_contact_field('Кто подписывает письмо с адресом автора пункта 2.4?'))

    def test_calendar_rule_uses_current_document_and_preserves_unit_and_trigger(self):
        source='4.2. ПА обязан принять заявку в работу в течение 2 рабочих дней с момента назначения.'
        question='В пресейле ИБ может ли ПА принять заявку через два календарных дня?'
        self.assertTrue(asks_calendar_intake(question))
        hits=search_index(source).intake_deadline()
        data=Handler._search_payload(question,hits,True,'security')
        claim=data['model_answer']['claims'][0]
        self.assertEqual(claim['text'],source)
        self.assertEqual(claim['references'][0]['point'],'4.2')
        self.assertIn('рабочий календарь',data['model_answer']['message'])
        self.assertFalse(search_index(source,source.replace('2 рабочих дней','3 рабочих дней')).intake_deadline())
        self.assertFalse(asks_calendar_intake(question+' Какой штраф за просрочку?'))
