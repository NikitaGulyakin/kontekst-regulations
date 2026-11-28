import os
import time
import unittest
from unittest.mock import patch

from app import Handler
from local_model import collect_evidence, qwen_evidence_answer
from retrieval import SearchIndex, process_subjects, requests_email_address


class ExtractiveReaderTests(unittest.TestCase):
    def test_scoped_search_keeps_the_requested_process(self):
        docs = [{'id':'ib', 'name':'ib', 'text':
                 '1.1. Оператор проверяет договор в CRM.\n\n'
                 '3.2. Перед анкетированием оператор проверяет контакты для опроса в CRM.'}]
        query = 'Что оператор должен проверить в CRM перед анкетированием?'
        hits = SearchIndex(docs).numbered_candidates(query, subjects=process_subjects(query))
        self.assertEqual([h['citations'][0]['number'] for h in hits], ['3.2'])

    def test_similar_operation_cannot_be_chosen_for_a_missing_process(self):
        quote = '1.2. В CRM проверяются договоры, которые зарегистрировал оператор.'
        hits=[dict(name='Дирекция ИБ', text=quote, citations=[dict(number='1.2',quote=quote)])]
        with patch.dict(os.environ,ASSISTANT_EXTRACTIVE_QWEN='1'), patch('local_model._timed_generate') as generate:
            result=qwen_evidence_answer('Что проверить в CRM перед анкетированием?',collect_evidence(hits),hits,
                                        department_context='Дирекция ИБ',deadline=time.monotonic()+15,prefer_direct=True)
        self.assertEqual(result['status'],'insufficient')
        generate.assert_not_called()

    def test_uncertain_department_and_missing_address_are_distinct(self):
        self.assertTrue(requests_email_address('Подскажите, пожалуйста, точный e-mail руководителя.'))
        payload=Handler._search_payload('Пока не знаю, чья дирекция отвечает за смету. Можно ли начать работы?', [], True, 'all')
        self.assertIn('clarification',payload)

    def test_explicit_duty_requires_named_action_and_actor(self):
        docs = [dict(id='x',name='x',text='2.1. Приёмка работ завершается подписанием акта.\n\n'
                     '2.2. За формальную приёмку работ заказчиком отвечает координатор.')]
        index=SearchIndex(docs)
        for q in ('Чья обязанность — формальная приёмка работ заказчиком?',
                  'Кто отвечает именно за формальную приёмку работ заказчиком?'):
            with self.subTest(q=q):
                self.assertEqual([r['citations'][0]['number'] for r in index.duty_candidates(q)],['2.2'])
        self.assertFalse(index.duty_candidates('Кто отвечает за предварительную приёмку работ?'))
