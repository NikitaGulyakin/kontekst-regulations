import time
import unittest
from unittest.mock import patch

from local_model import _scope_question, collect_evidence, qwen_evidence_answer
from retrieval import SearchIndex, numbered_citations


class QwenEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.hits = []
        for title, text in [('Проектная деятельность Дирекции ИБ', '1.1. Работы без сметы запрещены.'),
                            ('Техническая дирекция', '1.1. Без сметы требуется письменное указание руководителя.')]:
            self.hits.append({'title': title, 'text': text, 'citations': numbered_citations(text)})

    def invoke(self, question, responses, **kwargs):
        with patch('local_model._timed_generate', side_effect=responses) as generate:
            result = qwen_evidence_answer(question, collect_evidence(self.hits), self.hits,
                                          deadline=time.monotonic()+15, **kwargs)
        return result, generate.call_args_list

    def test_conflicting_candidates_trigger_only_a_scope_question(self):
        result, calls = self.invoke('Можно ли начать без сметы?',
                                    [{'E1':True,'E2':True},{'clarification':'Какое подразделение ведёт проект?'}])
        self.assertEqual(result['status'],'clarify')
        self.assertEqual([x.args[0] for x in calls],['select_evidence','scope_question'])

    def test_shared_prefix_cannot_hide_a_department_exception(self):
        base = '1.1. Начало работ без сметы запрещено.'
        for hit, suffix in zip(self.hits, ('', ' Исключение допускается по письменному согласованию.')):
            hit['text'] = base + suffix
            hit['citations'] = numbered_citations(hit['text'])
        response, _ = self.invoke('Могу начать без сметы?', [
            {'E1':True,'E2':True}, {'clarification':'О каком подразделении идёт речь?'}])
        self.assertEqual(response['status'],'clarify')

    def test_scope_options_after_question_are_checked_against_real_titles(self):
        titles = ['Проектная деятельность ИБ', 'Техническая дирекция']
        lead = 'О каком регламенте идёт речь? Варианты: '
        self.assertIn(' или ', _scope_question(lead + ', '.join(titles), titles))
        self.assertIsNone(_scope_question(lead + ', '.join(titles) + ', работайте без договора', titles))

    def test_no_requested_fact_has_no_draft(self):
        result, calls = self.invoke('Каков личный телефон?', [{'E1':False,'E2':False}])
        self.assertEqual(result, {'status':'insufficient'})
        self.assertEqual(len(calls),1)

    def test_department_named_in_question_restricts_both_phases(self):
        result, calls = self.invoke('В ТД можно начать без сметы?', [
            {'E2':True}, {'claims':[{'text':'Требуется письменное указание.', 'evidence_ids':['E2']}]}])
        self.assertEqual(result['status'],'answer')
        for call in calls:
            self.assertNotIn('Проектная деятельность Дирекции ИБ',call.args[1])
            self.assertIn('Техническая дирекция',call.args[1])

    def test_writer_can_recheck_empty_answer_only_in_selected_sources(self):
        result, calls = self.invoke('В ТД можно начать без сметы?', [
            {'E2':True}, {'claims':[]},
            {'status':'answer','claims':[{'text':'Требуется письменное указание.', 'evidence_ids':['E2']}]}])
        self.assertEqual(result['status'],'answer')
        self.assertEqual(calls[-1].args[0],'check_abstention')
        self.assertNotIn('Проектная деятельность Дирекции ИБ',calls[-1].args[1])

    def test_explicit_joint_project_can_get_separate_claims(self):
        result, calls = self.invoke('Сравните отдельно требования ИБ и ТД', [
            {'E1':True,'E2':True}, {'claims':[
                {'text':'В ИБ работы без сметы запрещены.', 'evidence_ids':['E1']},
                {'text':'В ТД требуется письменное указание.', 'evidence_ids':['E2']}]}])
        self.assertEqual(len(result['claims']),2)
        self.assertIn('отдельное утверждение',calls[-1].args[1])

    def test_adjacent_note_is_literal_and_stays_with_its_own_point(self):
        first='2.3. Расчёт выполняется по заявке.'
        note='Важно! Если срок пропущен, заявка отклоняется.'
        text='1.1. '+('Вводный текст. '*49).strip()+'\n\n'+first+'\n\n'+note+'\n\n2.4. Срок согласования составляет два дня.'
        index=SearchIndex([{'id':'doc','name':'doc.txt','text':text}])
        hits=index.point_hits('2.3',{'doc'})
        self.assertEqual(hits[0]['citations'],[{'number':'2.3','quote':first+'\n\n'+note}])
        self.assertNotIn(note,index.point_hits('2.4',{'doc'})[0]['literal_excerpt'])

    def test_mailbox_requires_an_actual_address_even_when_reader_votes_yes(self):
        response, calls = self.invoke('Какой почтовый ящик у руководителя?', [{'E1':True,'E2':True}])
        self.assertEqual(response, {'status':'insufficient'})
        self.assertEqual(len(calls), 1)

    def test_duration_rechecked_only_in_passages_with_a_duration(self):
        self.hits[1]['text'] += ' Срок согласования — три дня.'
        self.hits[1]['citations'] = numbered_citations(self.hits[1]['text'])
        response, calls = self.invoke('Какой срок согласования?', [
            {'E1':True,'E2':False}, {'E2':True},
            {'claims':[{'text':'Срок согласования — три дня.', 'evidence_ids':['E2']}]}])
        self.assertEqual(response['claims'][0]['evidence_ids'], ['E2'])
        self.assertEqual(calls[1].args[0], 'check_requested_value')
        self.assertNotIn('Проектная деятельность Дирекции ИБ', calls[1].args[1])

    def test_joint_answer_displays_verified_document_for_each_model_claim(self):
        response, _ = self.invoke('Сравните отдельно требования ИБ и ТД', [
            {'E1':True,'E2':True}, {'claims':[
                {'text':'Работы без сметы запрещены.', 'evidence_ids':['E1']},
                {'text':'Требуется письменное указание.', 'evidence_ids':['E2']}]}])
        for claim, hit in zip(response['claims'], self.hits):
            self.assertIn(hit['title'], claim['text'])

    def test_joint_answer_rejects_a_claim_attributed_to_the_other_department(self):
        response, _ = self.invoke('Сравните отдельно требования ИБ и ТД', [
            {'E1':True,'E2':True}, {'claims':[
                {'text':'В ТД работы без сметы запрещены.', 'evidence_ids':['E1']},
                {'text':'Требуется письменное указание.', 'evidence_ids':['E2']}]}])
        self.assertEqual(response, {'status':'insufficient'})

    def test_exact_quote_uses_its_own_point_in_the_same_document(self):
        self.hits[1]['title'] = self.hits[0]['title']
        text = self.hits[1]['text']
        response, _ = self.invoke('Как поступить без сметы?', [
            {'E1':True,'E2':True}, {'claims':[{'text':text, 'evidence_ids':['E1','E2']}]}])
        self.assertEqual(response['claims'], [{'text':text, 'evidence_ids':['E2']}])

    def test_deadline_candidates_preserve_each_departments_note(self):
        index = SearchIndex([
            {'id':'a','name':'a','text':'4.1. Заявка инициируется за пять дней до подачи предложения.'},
            {'id':'b','name':'b','text':'8.2. Расчёт оформляют в системе.\n\nВажно! Расчёт инициируется за две недели до подачи конкурса.'},
            {'id':'c','name':'c','text':'8.2. Через две недели инициируется пересмотр плана.'}])
        hits = index.submission_candidates('За сколько до подачи надо инициировать заявку?', 5)
        self.assertEqual({(h['document_id'],h['citations'][0]['number']) for h in hits}, {('a','4.1'),('b','8.2')})
        self.assertTrue(all(h['candidate_only'] for h in hits))
        self.assertFalse(index.submission_candidates('Кто утверждает сумму бюджета?', 5))
