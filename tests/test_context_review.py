import unittest
from app import Handler
from retrieval import SearchIndex, missing_condition, requested_literal

class ContextReviewTests(unittest.TestCase):
    def test_transposition_in_command_only(self):
        self.assertEqual(requested_literal('Нужен номер пункта со словами «поряодк работ».'),'поряодк работ')
        self.assertEqual(requested_literal('В каком пунтке сказано «поряодк работ»?'),'поряодк работ')
        self.assertFalse(requested_literal('В каком пункте изменили «порядок работ» и почему?'))

    def test_truncated_condition_suppresses_excerpt_and_department_guess(self):
        hits=[{'department':d} for d in ('technical','security')]
        data=Handler._search_payload('Что делать, если специалист выявляет?',hits,True,'all')
        self.assertEqual(data['model_answer']['status'],'clarify')
        self.assertNotIn('answer',data)
        self.assertNotIn('clarification',data)
        Handler._add_model_answer(data,'Что делать, если специалист выявляет?')
        self.assertEqual(data['model_answer']['status'],'clarify')
        self.assertFalse(missing_condition('Что делать, если специалист выявляет изменение сметы?'))
        self.assertTrue(missing_condition('Что делать, если специалист обнаруживает?'))
        self.assertFalse(missing_condition('Что делать, если специалист обнаруживает расхождение в смете?'))

    def test_same_full_condition_not_similar_prefix(self):
        index=SearchIndex([{'id':'1','name':'a','text':'1.4. Если смета проекта не готова, работы откладываются.'}])
        self.assertEqual(index.exact_condition_hits('Что делать, если смета проекта не готова?',5)[0]['citations'][0]['number'],'1.4')
        self.assertFalse(index.exact_condition_hits('Что делать, если смета проекта?',5))

    def test_source_hint_preserves_department_choice(self):
        quote='3.7. За проверку журнала отвечает координатор.'
        hit={'department':'security','name':'a','title':'Первый регламент','scoped_hint':True,
             'explicit_assignment':True,'text':quote,'literal_excerpt':quote,'citations':[{'number':'3.7','quote':quote}]}
        others=[{'department':'technical','name':'b','title':'Другой регламент'}]
        data=Handler._search_payload('Кто отвечает за проверку журнала?',[hit]+others,True,'all')
        self.assertEqual(set(o['id'] for o in data['clarification']['options']),{'security','technical'})
        self.assertEqual(data['answer_reference']['point'],'3.7')
        self.assertIn('Первый регламент',data['answer'])
        search_only=Handler._search_payload('Кто отвечает за проверку журнала?',[hit]+others,False,'all')
        self.assertNotIn('answer',search_only)

    def test_unique_participant_list_attributes_answer_to_the_document(self):
        quote = ('4.2. В случае нехватки внутренних ресурсов команда управления проектом '
                 '(Руководитель проекта, Архитектор проекта) выбирает исполнителя.')
        q = ('Что предусмотрено в случае нехватки внутренних ресурсов команда управления проектом '
             '(Руководитель проекта?')
        index = SearchIndex([dict(id='doc',name='doc',text=quote)])
        hit = index.participant_list_hit(q)
        self.assertIsNotNone(hit)
        hit.update(qualified_condition=True,title='Техническая дирекция',department='technical')
        data = Handler._search_payload(q,[hit],True,'all')
        claim = data['model_answer']['claims'][0]
        self.assertIn('«Техническая дирекция»',claim['text'])
        self.assertEqual(claim['references'][0]['quote'],quote)
        duplicate = SearchIndex([dict(id=n,name=n,text=quote) for n in ('one','two')])
        self.assertIsNone(duplicate.participant_list_hit(q))

    def test_literal_with_unfinished_parenthesis_is_searchable(self):
        self.assertFalse(missing_condition('Найдите точную цитату «в случае проверки (при наличии»?'))

    def test_deadline_requires_same_event_and_preceding_subject_in_same_document(self):
        prefix = '8.1. Сотрудник регистрирует заявку на выезд.'
        timing = '8.2. Заявка должна быть инициирована не менее чем за 5 рабочих дней до приезда группы.'
        question = 'Когда относительно приезда группы нужно инициировать заявку на выезд?'
        index = SearchIndex([{'id':'one', 'name':'a', 'text':prefix+'\n\n'+timing}])
        self.assertEqual(index.relative_application_deadline(question)[0]['literal_excerpt'], timing)
        self.assertFalse(index.relative_application_deadline(question.replace('группы', 'поставщика')))
        split = SearchIndex([{'id':'one', 'name':'a', 'text':prefix}, {'id':'two', 'name':'b', 'text':timing}])
        self.assertFalse(split.relative_application_deadline(question))

    def test_estimate_start_uses_rules_from_both_departments(self):
        docs = [{'id':'a','name':'a','text':'1.1. При отсутствии согласованной Сметы начинать работы запрещается.'},
                {'id':'b','name':'b','text':'2.3. Без согласованной сметы работы выполняться не могут.'},
                {'id':'c','name':'c','text':'3.1. Итог согласованной сметы проекта указан в системе.'}]
        hits = SearchIndex(docs).start_without_estimate('Если смету не согласовали, можно начинать работы?', 5)
        self.assertEqual({hit['document_id'] for hit in hits}, {'a','b'})
