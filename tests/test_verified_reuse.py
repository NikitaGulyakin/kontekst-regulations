from contextlib import ExitStack
import json
import os
import unittest
from unittest.mock import patch

import local_model as reader


class VerifiedAnswerReuseTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        reader._VERIFIED_POINTS.clear()
        self.addCleanup(reader._VERIFIED_POINTS.clear)
        stack.enter_context(patch.dict(os.environ, ASSISTANT_LOCAL_MODEL='1',
                                     ASSISTANT_LOCAL_MODEL_NAME='qwen3-four-regulations:8b',
                                     ASSISTANT_LOCAL_MODEL_DIGEST='a'*64, ASSISTANT_EXTRACTIVE_QWEN='1'))
        self.pin = stack.enter_context(patch.object(reader, 'verify_local_model'))
        self.confirm = True
        self.request = stack.enter_context(patch.object(reader, '_request', side_effect=self.generate))
        self.question = 'Кто готовит реестр передачи образцов в ТД?'
        self.point = '3.2. Реестр передачи образцов готовит координатор.'
        self.hits = [dict(title='Техническая дирекция', document_id='doc', version='1', text=self.point,
                          citations=[dict(number='3.2', quote=self.point)])]

    def generate(self, method, path, payload, timeout):
        fields = payload['format']['properties']
        result = {'point':'E1'} if 'point' in fields else {'supported':self.confirm}
        return dict(done=True, response=json.dumps(result), prompt_eval_count=50, eval_count=8)

    def answer(self):
        return reader.make_draft(self.question, self.hits, department_context='Техническая дирекция')

    def test_exact_repeat_rebuilds_claim_and_rechecks_model_identity(self):
        first = self.answer()
        self.assertEqual(first['status'], 'draft')
        self.assertEqual([s['input_tokens'] for s in first['usage']['stages']], [50,50])
        second = self.answer()
        self.assertEqual(first['claims'], second['claims'])
        self.assertTrue(second['usage']['verified_answer_reused'])
        self.assertEqual((self.request.call_count, self.pin.call_count), (2,2))
        self.assertEqual((second['usage']['calls'],second['usage']['input_tokens'],second['usage']['output_tokens']), (0,0,0))
        second['claims'][0]['text']='изменено клиентом'
        self.assertEqual(self.answer()['claims'],first['claims'])

    def test_rejection_and_changed_inputs_never_reuse_the_positive(self):
        self.confirm = False
        self.assertEqual(self.answer()['status'],'insufficient')
        self.assertFalse(reader._VERIFIED_POINTS)
        self.confirm = True
        self.assertEqual(self.answer()['status'],'draft')
        self.confirm = False
        self.hits[0]['version']='2'
        self.assertEqual(self.answer()['status'],'insufficient')
        self.hits[0]['version']='1'
        self.question += ' Всегда?'
        self.assertEqual(self.answer()['status'],'insufficient')
        self.assertEqual(self.request.call_count,8)

    def test_change_in_original_question_gets_its_own_check(self):
        self.answer()
        self.question = 'Добрый день! ' + self.question
        next_answer = self.answer()
        self.assertNotIn('verified_answer_reused', next_answer['usage'])
        self.assertEqual(self.request.call_count, 4)

    def test_retention_and_competing_regulations(self):
        with patch.object(reader,'_VERDICT_TTL',0):
            self.answer()
            self.assertNotIn('verified_answer_reused',self.answer()['usage'])
        key = reader._verified_key
        base = key(self.question,'','ТД',self.hits,[])
        for other in (key(self.question,'При условии А','ТД',self.hits,[]),
                      key(self.question,'','ИБ',self.hits,[]),
                      key(self.question,'','ТД',self.hits*2,[])):
            self.assertNotEqual(base,other)
        with patch.dict(os.environ,ASSISTANT_LOCAL_MODEL_DIGEST='b'*64):
            self.assertNotEqual(base,key(self.question,'','ТД',self.hits,[]))

    def test_exact_duty_still_requires_full_verification(self):
        self.question = 'В ТД кто отвечает именно за организацию отчётности по проекту?'
        self.point = '3.2. За организацию отчетности по проекту отвечает Руководитель проекта.'
        hit = self.hits[0]
        hit['text'] = hit['citations'][0]['quote'] = self.point
        self.confirm = False
        rejected = self.answer()
        self.assertEqual(rejected['status'], 'insufficient')
        self.assertEqual([x['stage'] for x in rejected['usage']['stages']], ['verify'])
        self.assertFalse(reader._VERIFIED_POINTS)
        self.confirm = True
        accepted = self.answer()
        self.assertEqual(accepted['claims'][0]['references'][0]['quote'], self.point)
        self.assertEqual([x['stage'] for x in accepted['usage']['stages']], ['verify'])

    def test_unscoped_exact_duty_is_verified_and_labelled_with_its_source(self):
        from app import Handler
        from retrieval import SearchIndex
        point = '4.1. За контроль выполнения приемки образцов отвечает координатор.'
        q = 'Кто отвечает за контроль выполнения приемки образцов?'
        doc = dict(id='sample', name='Проект', text=point)
        index = SearchIndex([doc])
        original = index.point_hits('4.1', {'sample'})
        original[0].update(title='Техническая дирекция',department='technical')
        hits = index.qualified_assignment(q, original)
        self.assertEqual(len(hits),1)
        payload = {'filters':{'department':'all'},'results':hits}
        Handler._add_model_answer(payload,q)
        answer = payload['model_answer']
        self.assertTrue(answer['claims'][0]['text'].startswith('По регламенту «Техническая дирекция».'))
        self.assertEqual(answer['claims'][0]['references'][0]['quote'],point)
        self.assertEqual([s['stage'] for s in answer['usage']['stages']],['verify'])
        for note in ('4.2. За контроль выполнения приемки образцов отвечает инженер.',
                     '4.3. В виде исключения контроль выполнения приемки образцов поручается руководителю.'):
            competing = SearchIndex([doc,dict(id='second',name='Другой проект',text=note)])
            self.assertEqual(competing.qualified_assignment(q,original),[])

    def test_colon_department_does_not_override_source_scope(self):
        quote = '3.2. За проверку образцов отвечает координатор.'
        self.assertTrue(reader._exact_duty_question('ТД: кто отвечает за проверку образцов?', quote, {'technical'}))
        self.assertFalse(reader._exact_duty_question('ДБРЦТ: кто отвечает за проверку образцов?', quote, {'technical'}))

    def test_duty_matching_preserves_conditions_and_department(self):
        quote = '3.2. За проверку образцов отвечает координатор.'
        for q in ('В ДБРЦТ кто отвечает за проверку образцов?',
                  'Кто не отвечает за проверку образцов?',
                  'Кто отвечает за проверку образцов по понедельникам?',
                  'Кто отвечает за проверку и маркировку образцов?',
                  'Кто отвечает за проверку образцов? Кому позвонить?'):
            with self.subTest(q=q):
                self.assertFalse(reader._exact_duty_question(q, quote, {'technical'}))
        question = 'Кто отвечает за проверку образцов?'
        self.assertFalse(reader._exact_duty_question(question, quote + ' Есть исключения.', {'technical'}))
        self.assertFalse(reader._exact_duty_question(question, quote, set()))
        self.assertFalse(reader._exact_duty_question(question, quote, {'technical', 'security'}))
