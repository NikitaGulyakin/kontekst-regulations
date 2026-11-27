import unittest

from app import Handler
from local_model import collect_evidence
from retrieval import SearchIndex, numbered_citations


class ChatFieldTests(unittest.TestCase):
    def test_scoped_retrieval_returns_complete_points_for_verification(self):
        text = '4.1. При ревизии аналитик оформляет ведомость.\n\n4.2. Ведомость подписывает координатор смены.'
        index = SearchIndex([dict(id='doc', name='doc', text=text)])
        hits = index.numbered_candidates('Кем подписывается ведомость смены?')
        self.assertEqual(hits[0]['citations'][0]['number'], '4.2')
        self.assertTrue(hits[0]['candidate_only'])
        self.assertIn(hits[0]['literal_excerpt'], text)

    def test_conflicting_role_blocks_shared_assignment(self):
        docs = [dict(id=str(n),name=str(n),text='4.1. За выпуск ведомости отвечает '+role+'.')
                for n,role in enumerate(['Куратор','Куратор','Диспетчер'])]
        q = 'За выпуск ведомости у нас кто в итоге отвечает?'
        self.assertEqual(SearchIndex(docs).shared_assignment(q), [])
        self.assertEqual(len(SearchIndex(docs[:2]).shared_assignment(q)),2)
        self.assertEqual(SearchIndex(docs[:2]).shared_assignment(q+' В ночную смену?'), [])

    def test_model_keeps_original_anchor_after_ranking(self):
        text = '\n\n'.join([f'4.{i}. Отчёт отдела сдаётся утром.' for i in range(1,10)]
                           + ['4.10. Лист проверки архива заверяет оператор смены.'])
        refs = collect_evidence([dict(text=text,citations=numbered_citations(text))],
                                rank_for='Кто заверяет лист проверки архива?')
        self.assertEqual((refs[0]['id'],refs[0]['point'],refs[0]['citation_index']),('E1','4.10',10))

    def test_excerpt_removed_when_it_points_to_an_unrelated_point(self):
        data = dict(answer='текст', answer_reference=dict(point='4.1',source=1),
                    model_answer=dict(claims=[dict(references=[dict(point='4.2',source=1)])]))
        Handler._align_excerpt(data)
        self.assertNotIn('answer',data)
        self.assertNotIn('answer_reference',data)

    def test_scoped_question_can_be_answered_from_one_complete_model_selected_point(self):
        import time
        from unittest.mock import patch
        from local_model import qwen_evidence_answer
        text = '3.2. Комплект принимает мастер, кроме ночной смены.'
        hits=[dict(text=text,title='Проекты Технической дирекции',citations=numbered_citations(text))]
        with patch('local_model._timed_generate',return_value={'point':'E1'}) as generate:
            result=qwen_evidence_answer('Кто принимает комплект?',collect_evidence(hits),hits,
                                        department_context='ТД',deadline=time.monotonic()+10,prefer_direct=True)
        self.assertEqual(generate.call_args.args[0],'select_complete_point')
        self.assertEqual(result['claims'][0]['text'],'Комплект принимает мастер, кроме ночной смены.')

    def test_excerpt_can_link_to_the_second_result(self):
        quote='4.4. Запись заверяет оператор.'
        data=dict(answer='Первая выдержка',results=[{'title':'A'},{'title':'Б','text':quote,'status':'current',
                  'citations':[{'number':'4.4','quote':quote}]}],
                  model_answer={'claims':[{'references':[{'source':2,'point':'4.4','citation_index':1}]}]})
        Handler._align_excerpt(data)
        self.assertEqual(data['answer_reference'],{'source':2,'point':'4.4','citation_index':1})
        self.assertTrue(data['answer'].endswith('[2]'))

    def test_identical_assignments_are_checked_as_one_rule_and_keep_all_citations(self):
        import time
        from unittest.mock import patch
        from local_model import qwen_evidence_answer
        hits=[]
        for title, text in [('Проекты ДБРЦТ','4.1. За выпуск ведомости отвечает РП.'),
                            ('Техническая дирекция','3.8. За выпуск ведомости отвечает Руководитель проекта.')]:
            hits.append(dict(text=text,title=title,shared_assignment=True,citations=numbered_citations(text)))
        with patch('local_model._timed_generate',return_value={'supported':True}) as generate:
            result=qwen_evidence_answer('За выпуск ведомости кто отвечает?',collect_evidence(hits),hits,
                                        deadline=time.monotonic()+10,prefer_direct=True)
        self.assertEqual(generate.call_args.args[0],'verify_shared_assignment')
        self.assertEqual(generate.call_count,1)
        self.assertEqual(result['claims'][0]['evidence_ids'],['E1','E2'])

    def test_statement_about_starting_work_includes_both_departments(self):
        index=SearchIndex([
            dict(id='one',name='one',text='4.4. Без согласованной сметы работы не могут выполняться.'),
            dict(id='two',name='two',text='3.9. Начинать работы без согласованной сметы запрещено.')])
        for wording in ('Запускаем работы без согласованной сметы. Ждать?', 'Начинают работы без согласованной сметы. Можно?'):
            with self.subTest(wording=wording):
                self.assertEqual({h['document_id'] for h in index.start_without_estimate(wording,5)}, {'one','two'})
