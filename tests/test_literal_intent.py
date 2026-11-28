import os
import unittest
from unittest.mock import patch
from retrieval import SearchIndex, requested_literal, deadline_subject
from app import Handler, generate_answer
from local_model import make_draft

class LiteralIntentTests(unittest.TestCase):
    def setUp(self):
        self.quote='2.3. Смету передают в архив проекта исключительно после согласования.'
        self.index=SearchIndex([{'id':'one','name':'a','text':'2.2. Заявка проходит проверку.\n\n'+self.quote}])

    def test_strict_phrase_citation_round_trip(self):
        q='Покажите пункт со словами «в архив проекта».'
        hits=self.index.search(q)
        self.assertEqual(hits[0]['literal_excerpt'],self.quote)
        data=Handler._search_payload(q,hits,True,'security')
        ref=data['answer_reference']
        self.assertEqual(hits[ref['source']-1]['citations'][ref['citation_index']-1]['quote'],self.quote)
        self.assertIn(self.quote,data['answer'])
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL':'1'}), patch('local_model._request') as remote:
            answer=make_draft(q,hits)
        self.assertEqual(answer['claims'][0]['references'][0]['point'],'2.3')
        remote.assert_not_called()

    def test_list_heading_can_locate_a_phrase_without_answering_a_continuation(self):
        heading = '2.1. Для начала согласования специалист подготавливает документы:'
        index = SearchIndex([dict(id='doc', name='Проект', text=heading)])
        with patch.dict(os.environ, ASSISTANT_LOCAL_MODEL='1'), patch('local_model._request') as remote:
            for question, status in (
                ('Где встречается фраза «специалист подготавливает документы»?', 'draft'),
                ('Как продолжается положение «специалист подготавливает документы»?', 'insufficient'),
            ):
                answer = make_draft(question, index.search(question))
                self.assertEqual(answer['status'], status)
                if status == 'draft':
                    self.assertEqual(answer['claims'][0]['references'][0]['quote'], heading)
            remote.assert_not_called()

    def test_slightly_different_literal_is_absent_and_qualifier_is_preserved(self):
        self.assertFalse(self.index.search('Где встречается фраза «в архив проекта без согласования»?'))
        self.assertFalse(requested_literal('Кто подписывает «смету» после согласования?'))
        self.assertFalse(requested_literal('Найдите точную цитату «в архив проекта» и назовите исполнителя.'))

    def test_deadline_is_bound_to_object_and_condition(self):
        idx=SearchIndex([{'id':'d','name':'d','text':'1.3. Пропуск должен оформляться строго до начала работ.'}])
        q='Хочу уточнить: до какого момента следует оформить пропуск?'
        self.assertEqual(deadline_subject(q),'пропуск')
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL':'1'}), patch('local_model._request') as remote:
            answer=make_draft(q,idx.search(q),department_context='Техническая дирекция')
        remote.assert_not_called()
        self.assertIn('до начала работ',answer['claims'][0]['text'])
        self.assertFalse(deadline_subject('До какого момента следует оформить пропуск и кто его подписывает?')=='пропуск')

    def test_count_and_interval_must_apply_to_same_role_object_and_action(self):
        quote='4.3. АП запрашивает у группы резервных кандидатов (не менее 2-х) и обновляет список не чаще одного раза в месяц. В запросе АП предоставляет следующую информацию:'
        index=SearchIndex([{'id':'one','name':'a','text':quote}])
        q='Сколько резервных кандидатов должен запросить АП и как часто обновлять список?'
        hits=index.search(q)
        self.assertIn('не чаще',hits[0]['count_sentence'])
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL':'1'}), patch('local_model._request') as remote:
            answer=make_draft(q,hits,department_context='Дирекция ИБ')
        self.assertEqual(answer['claims'][0]['references'][0]['quote'],quote)
        remote.assert_not_called()
        for other in (q.replace('АП','РП'),q.replace('обновлять список','обновлять паспорт')):
            self.assertFalse(any(h.get('count_sentence') for h in index.search(other)))

    def test_actor_assignment_preserves_scope_and_rejects_competing_roles(self):
        def index(text):
            return SearchIndex([{'id':'d','name':'d','text':text}])
        q='Кто отвечает за выбор исполнителя?'
        source='2.1. За выбор исполнителя отвечает координатор.'
        for wording in [q,'Расскажите, пожалуйста, '+q.lower()]:
            self.assertEqual(index(source).assigned_actor_hits(wording,5)[0]['literal_excerpt'],source)
        self.assertFalse(index(source).assigned_actor_hits(q.replace('?', ' после отказа?'),5))
        self.assertFalse(index(source+'\n\n2.2. За выбор исполнителя отвечает инженер.').assigned_actor_hits(q,5))
