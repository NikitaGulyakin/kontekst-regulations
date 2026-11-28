import os
import unittest
from unittest.mock import patch

import local_model
from retrieval import SearchIndex, requested_point


class MatchedProvisionTests(unittest.TestCase):
    def setUp(self):
        self.rule = '3.1. Если склад закрыт, диспетчер переносит доставку. Срочные заявки согласуются отдельно.'
        self.duty = '4.1. За сверку планов отвечает начальник смены.'
        self.index = SearchIndex([{'id':'a','name':'Склад','text':self.rule+'\n\n'+self.duty}])

    def test_matches_entire_duty_or_condition_with_remaining_exceptions(self):
        role = self.index.matching_provision('Кому поручена задача «сверку планов»?', {'a'})
        self.assertEqual(role[0]['matched_answer'], 'начальник смены')
        hit, = self.index.matching_provision('Если склад закрыт, какой следующий шаг предписывает наш регламент?', {'a'})
        self.assertEqual(hit['literal_excerpt'], self.rule)
        self.assertEqual(hit['citations'], [{'number':'3.1', 'quote':self.rule}])

    def test_false_conditions_ambiguous_roles_and_departments(self):
        query = 'Кто отвечает за сверку планов?'
        both = SearchIndex([{'id':doc,'name':doc,'text':self.duty} for doc in ('a','b')])
        self.assertEqual(both.matching_provision(query, {'a','b'}), [])
        self.assertEqual(both.matching_provision(query, {'c'}), [])
        self.assertEqual(self.index.matching_provision('Если склад не закрыт, какой следующий шаг предписывает наш регламент?', {'a'}), [])
        self.assertEqual(self.index.matching_provision('Кто отвечает за сверку планов и оплату?', {'a'}), [])

    def test_negation_never_becomes_part_of_the_actor(self):
        index = SearchIndex([{'id':'a','name':'Склад','text':'1.3. РП не направляет счета в архив отдела.'}])
        self.assertEqual(index.matching_provision('Кто направляет счета в архив отдела?', {'a'}), [])

    def test_a_second_condition_cannot_be_consumed_as_an_answer(self):
        rule='2.1. Если нужны и доставка, и монтаж, то руководитель согласует общий срок.'
        index=SearchIndex([{'id':'a','name':'Склад','text':rule}])
        hit,=index.matching_provision('Если нужны и доставка, какой следующий шаг предписывает наш регламент?', {'a'})
        self.assertEqual(hit['additional_condition'],'и монтаж')
        self.assertEqual(hit['matched_answer'],'руководитель согласует общий срок')
        self.assertEqual(hit['citations'][0]['quote'],rule)

    def test_budget_assignment_requires_same_spending_purpose_and_unique_role(self):
        rule = '8.2. За управление бюджетом на риски отвечает куратор проекта.'
        index = SearchIndex([{'id': 'a', 'name': 'Отдел', 'text': rule}])
        hit, = index.matching_provision('Кто контролирует бюджет, выделенный на риски?', {'a'})
        self.assertEqual(hit['matched_answer'], 'куратор проекта')
        self.assertEqual(hit['literal_excerpt'], rule)
        for query in ('Кто утверждает бюджет на риски?', 'Кто ведет бюджет на закупки?',
                      'Кто контролирует бюджет на риски и материалы?'):
            self.assertFalse(index.matching_provision(query, {'a'}), query)
        multiple = SearchIndex([{'id': 'a', 'name': 'Отдел', 'text': rule +
                                '\n\n8.3. За контроль бюджета на риски отвечает контролер.'}])
        self.assertFalse(multiple.matching_provision('Кто контролирует бюджет на риски?', {'a'}))

    def test_creator_condition_preserves_negation_scope_and_acting_role(self):
        rule = '7.3. Если заявка была создана не BDM Дирекции ИБ, то сотрудник 1 линии закрывает карточку.'
        index = SearchIndex([{'id': 'a', 'name': 'Пресейл', 'text': rule}])
        query = 'Автор заявки не BDM. Что делает первая линия?'
        hit, = index.matching_provision(query, {'a'})
        self.assertEqual(hit['literal_excerpt'], rule)
        for other in (query.replace('не BDM', 'BDM'), query.replace('BDM', 'SS'),
                      query.replace('первая линия', 'куратор'), query.replace('Автор', 'Получатель')):
            self.assertFalse(index.matching_provision(other, {'a'}), other)
        unqualified = SearchIndex([{'id': 'a', 'name': 'Отдел', 'text': rule.replace(' Дирекции ИБ', '')}])
        self.assertFalse(unqualified.matching_provision(query.replace('BDM', 'BDM Дирекции ИБ'), {'a'}))

    def test_point_navigation_preserves_title_and_does_not_answer_other_questions(self):
        self.assertEqual(requested_point('Подскажите, о чём говорится в п. 8.2?'), ('8.2', ''))
        self.assertEqual(requested_point('В каком документе искать пункт 8.2?'), ('8.2', ''))
        self.assertEqual(requested_point('Что говорится в п. 8.2 регламента «Отдел»?'), ('8.2', 'Отдел'))
        for q in ('Что говорится в п. 8.2 про увольнение?', 'Покажите пункт 8.2 и 9.1',
                  'Какой документ содержит п. 8.2? Кому написать жалобу?'):
            self.assertIsNone(requested_point(q), q)

    def test_recovery_only_accepts_an_extracted_source_answer(self):
        q='Кто отвечает за сверку планов?'
        hit,=self.index.matching_provision(q,{'a'})
        hit['title']='Проектная деятельность Дирекции ИБ'
        env={'ASSISTANT_LOCAL_MODEL':'1','ASSISTANT_LOCAL_MODEL_NAME':local_model.QWEN3_HEAD_Q8,
             'ASSISTANT_LOCAL_MODEL_DIGEST':'a'*64,'ASSISTANT_EXTRACTIVE_QWEN':'1'}
        for value,expected in [('начальник смены','draft'),('диспетчер','insufficient'),('','insufficient')]:
            with self.subTest(value=value),patch.dict(os.environ,env),patch('local_model.verify_local_model'), \
                patch('local_model._timed_generate',side_effect=[{'supported':False},{'answer':value}]) as calls:
                result=local_model.make_draft(q,[hit],department_context='Дирекция ИБ')
                self.assertEqual(result['status'],expected)
                self.assertEqual([call.args[0] for call in calls.call_args_list],['verify_matched_provision','extract_answer_span'])
                if expected=='draft':
                    self.assertEqual(result['claims'][0]['references'][0]['quote'],self.duty)
