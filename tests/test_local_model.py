import json
import os
import unittest
from unittest.mock import patch

import local_model


class LocalModelTests(unittest.TestCase):
    def setUp(self):
        self.quote = '1.1. Агентский договор подписывает юрист при наличии доверенности.'
        self.hits = [{'text':self.quote, 'citations':[{'number':'1.1','quote':self.quote}], 'context':{}}]
        self.candidate = {'status':'answer','clarification':'',
                          'claims':[{'text':'Договор подписывает юрист при наличии доверенности.', 'evidence_ids':['E1']}]}
        self.env = {'ASSISTANT_LOCAL_MODEL':'1', 'ASSISTANT_LOCAL_MODEL_DIGEST':'a'*64}

    def test_evidence_must_be_present_literal_and_numbered(self):
        self.assertEqual(local_model.collect_evidence(self.hits)[0]['quote'], self.quote)
        for bad in [{'number':'1.2','quote':'Посторонняя фраза которой нет в тексте.'},
                    {'number':'abc','quote':self.quote}, {'number':'1.1','quote':'Коротко.'}]:
            self.assertEqual(local_model.collect_evidence([{'text':self.quote,'citations':[bad]}]), [])

    def test_truncated_paragraph_is_not_presented_as_complete_evidence(self):
        partial = '1.1. Договор подписывает юрист при наличии'
        hit = {'text':partial, 'citations':[{'number':'1.1','quote':partial}], 'context':{'after':'доверенности.'}}
        self.assertEqual(local_model.collect_evidence([hit]), [])

    def test_heading_followed_by_list_is_not_standalone_evidence(self):
        heading = '1.6. Рекомендуемые сроки выдачи:'
        hit = {'text':heading + '\n\nдля точных оценок — 5 рабочих дней.',
               'citations':[{'number':'1.6','quote':heading}], 'context':{}}
        self.assertEqual(local_model.collect_evidence([hit]), [])

    def test_exception_and_specific_exception_must_be_retained(self):
        quote = '2.4. Бюджетная оценка не может использоваться для подачи в конкурс (за исключением RFI).'
        reference = {'quote':quote}
        missing = [{'text':'Бюджетная оценка не используется для конкурса.', 'references':[reference]}]
        self.assertFalse(local_model.preserves_known_qualifiers(missing))
        vague = [{'text':'Бюджетная оценка не используется, кроме некоторых исключений.', 'references':[reference]}]
        self.assertFalse(local_model.preserves_known_qualifiers(vague))
        valid = [{'text':'Оценка не используется для конкурса, за исключением RFI.', 'references':[reference]}]
        self.assertTrue(local_model.preserves_known_qualifiers(valid))
        self.assertIn('за исключением RFI', local_model.qualifier_retry_hints(missing))

    def test_direct_use_rule_keeps_entire_scope_and_link_without_inference(self):
        quote = '3.2. Сводная таблица не может использоваться для передачи в архив (за исключением ABC), сверки и согласования.'
        hits = [{'text':quote, 'citations':[{'number':'3.2', 'quote':quote}]}]
        question = 'Можно ли использовать сводную таблицу для передачи в архив?'
        with patch.dict(os.environ, self.env), patch('local_model._request') as request:
            answer = local_model.make_draft(question, hits)
        request.assert_not_called()
        claim, = answer['claims']
        self.assertEqual(claim['text'], quote.split(' ', 1)[1])
        self.assertEqual((claim['references'][0]['point'], answer['usage']['calls']), ('3.2', 0))
        evidence = local_model.collect_evidence(hits)
        for different in (question.replace('архив', 'архив без согласования'),
                          question.replace('передачи в архив', 'сверки'),
                          question.replace('использовать', 'не использовать')):
            self.assertIsNone(local_model.quoted_use_exception(different, evidence))
        other = {'quote':'7.1. Сводная таблица может использоваться для передачи в архив при наличии решения.'}
        self.assertIsNone(local_model.quoted_use_exception(question, evidence + [other]))

    def test_model_failure_records_stage_without_prompt(self):
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[self.candidate, local_model.LocalModelError('Тайм-аут')]):
            answer = local_model.make_draft('Кто подписывает договор?', self.hits)
        self.assertEqual([(s['stage'], s['completed']) for s in answer['usage']['stages']],
                         [('generate', True), ('verify', False)])
        self.assertNotIn('договор', str(answer['usage']))

    def test_only_adjacent_exception_of_exact_clause_is_restored(self):
        ref = {'quote':'2.4. Оценка не используется для конкурса (за исключением RFI), а также для цены.'}
        exact = [{'text':'Оценка не используется для конкурса.', 'references':[ref]}]
        repaired = local_model.restore_adjacent_literal_exception(exact)
        self.assertEqual(repaired[0]['text'], 'Оценка не используется для конкурса (за исключением RFI).')
        self.assertTrue(local_model.preserves_known_qualifiers(repaired))
        unrelated = [{'text':'Оценка полностью запрещена во всех случаях.', 'references':[ref]}]
        self.assertEqual(local_model.restore_adjacent_literal_exception(unrelated), unrelated)

    def test_repaired_answer_is_what_the_model_verifies(self):
        quote = '2.4. Оценка не используется для конкурса (за исключением RFI), а также для цены.'
        hits = [{'text':quote, 'citations':[{'number':'2.4','quote':quote}]}]
        candidate = {'status':'answer', 'clarification':'', 'claims':[{'text':'Оценка не используется для конкурса.', 'evidence_ids':['E1']}]}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[candidate, {'supported':True}]) as generate:
            result = local_model.make_draft('Можно ли использовать оценку для конкурса?', hits)
        self.assertEqual(result['status'], 'draft')
        self.assertIn('за исключением RFI', result['claims'][0]['text'])
        self.assertIn('за исключением RFI', generate.call_args_list[1].args[0])

    def test_separate_customer_contract_is_not_presented_as_subcontract_answer(self):
        a = {'text':'Договор с субподрядчиком подписывает логист.', 'references':[{'quote':'a'}]}
        b = {'text':'Договор с заказчиком подписывает менеджер.', 'references':[{'quote':'b'}]}
        question = 'Кто подписывает договор с субподрядчиком?'
        self.assertEqual(local_model.filter_unrelated_contract_claims(question, [a,b]), [a])
        both = 'Кто подписывает договор с субподрядчиком и договор с заказчиком?'
        self.assertEqual(local_model.filter_unrelated_contract_claims(both, [a,b]), [a,b])

    def test_unsupported_absence_and_missed_constraint_are_rejected(self):
        a = [{'text':'Рекомендуемые сроки не указаны.', 'references':[{'quote':'1.6. Рекомендуемые сроки выдачи: 5 дней.'}]}]
        b = [{'text':'Заявку подают за 3 дня.', 'references':[{'quote':'1.5. Заявку инициируют не менее чем за 3 дня.'}]}]
        self.assertFalse(local_model.preserves_known_qualifiers(a))
        self.assertFalse(local_model.preserves_known_qualifiers(b))

    def test_absence_from_document_is_not_proved_by_an_unrelated_excerpt(self):
        for text in ('Пароль не упоминается в документе.', 'Документ не содержит информации о пароле.'):
            with self.subTest(text=text):
                candidate = {'status':'answer', 'clarification':'',
                             'claims':[{'text':text, 'evidence_ids':['E1']}]}
                with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
                     patch('local_model._generate', return_value=candidate):
                    result = local_model.make_draft('Какой пароль?', self.hits)
                self.assertEqual(result['status'], 'insufficient')
                self.assertNotIn('claims', result)

    def test_disabled_and_missing_evidence_do_not_call_model(self):
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL':'0'}), patch('local_model._request') as request:
            self.assertEqual(local_model.make_draft('Кто подписывает?', self.hits)['status'], 'unavailable')
            request.assert_not_called()
        with patch.dict(os.environ, self.env), patch('local_model._request') as request:
            self.assertEqual(local_model.make_draft('Кто подписывает?', [])['status'], 'insufficient')
            request.assert_not_called()

    def test_password_question_with_only_related_paragraph_is_not_answered(self):
        with patch.dict(os.environ, self.env), patch('local_model._generate') as generate:
            result = local_model.make_draft('Какой пароль используется для подписания договора?', self.hits)
        self.assertEqual(result['status'], 'insufficient')
        self.assertNotIn('claims', result)
        generate.assert_not_called()

    def test_validated_draft_contains_literal_source_link(self):
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[self.candidate, {'supported':True}]):
            result = local_model.make_draft('Кто подписывает?', self.hits)
        self.assertEqual(result['status'], 'draft')
        ref = result['claims'][0]['references'][0]
        self.assertEqual((ref['source'], ref['point'], ref['citation_index']), (1,'1.1',1))
        self.assertEqual(ref['quote'], self.quote)

    def test_usage_sums_generation_and_review_without_saving_text(self):
        responses = [
            {'response':json.dumps(self.candidate), 'done':True, 'prompt_eval_count':100, 'eval_count':20},
            {'response':'{"supported": true}', 'done':True, 'prompt_eval_count':50, 'eval_count':3},
        ]
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._request', side_effect=responses):
            result = local_model.make_draft('Конфиденциальный вопрос', self.hits)
        usage = result['usage']
        self.assertEqual((usage['calls'],usage['input_tokens'],usage['output_tokens']), (2,150,23))
        self.assertTrue(usage['complete'])
        self.assertNotIn('Конфиденциальный', json.dumps(usage, ensure_ascii=False))

    def test_timeout_marks_token_usage_incomplete(self):
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._request', side_effect=local_model.LocalModelError('Тайм-аут')):
            result = local_model.make_draft('Вопрос', self.hits)
        self.assertEqual(result['status'], 'unavailable')
        self.assertEqual(result['usage']['unknown_calls'], 1)
        self.assertFalse(result['usage']['complete'])

    def test_model_gets_glossary_for_roles_without_using_it_as_evidence(self):
        quote = '1.1. РП подписывает договор при наличии доверенности.'
        hits = [{'text':quote, 'citations':[{'number':'1.1','quote':quote}]}]
        candidate = {'status':'answer', 'clarification':'', 'claims':[{'text':'РП подписывает договор при наличии доверенности.', 'evidence_ids':['E1']}]}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[candidate, {'supported':True}]) as generate:
            result = local_model.make_draft('Кто подписывает договор?', hits)
        self.assertEqual(result['status'], 'draft')
        self.assertIn('РП — Руководитель проекта', generate.call_args_list[0].args[0])
        self.assertEqual(result['claims'][0]['references'][0]['quote'], quote)

    def test_invalid_reference_and_invented_number_are_not_shown(self):
        for claim in [{'text':'Подписывает юрист.', 'evidence_ids':['E99']},
                      {'text':'Договор действует 10 дней.', 'evidence_ids':['E1']},
                      {'text':'Текст [999]', 'evidence_ids':['E1']}]:
            with self.subTest(claim=claim), patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
                 patch('local_model._generate', return_value={'status':'answer','claims':[claim],'clarification':''}):
                self.assertEqual(local_model.make_draft('Вопрос', self.hits)['status'], 'insufficient')

    def test_failed_model_screen_never_returns_claim(self):
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[self.candidate, {'supported':False}, self.candidate, {'supported':False}]):
            result = local_model.make_draft('Кто подписывает?', self.hits)
        self.assertEqual(result['status'], 'insufficient')
        self.assertNotIn('claims', result)

    def test_retry_after_unmatched_reference_must_pass_checks(self):
        invalid = {'status':'answer', 'clarification':'', 'claims':[{'text':'Договор на 7 дней.', 'evidence_ids':['E1']}]}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[invalid, self.candidate, {'supported':True}]) as generate:
            result = local_model.make_draft('Кто подписывает?', self.hits)
        self.assertEqual(result['status'], 'draft')
        self.assertEqual(generate.call_count, 3)
        self.assertIn('Предыдущий вариант отклонён', generate.call_args_list[1].args[0])

    def test_repeat_department_question_retries_without_ignoring_other_clarifications(self):
        first = {'status':'clarify','clarification':'Какое подразделение?', 'claims':[]}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[first, self.candidate, {'supported':True}]) as generate:
            result = local_model.make_draft('Кто подписывает?', self.hits, department_context='Дирекция ИБ')
        self.assertEqual(result['status'], 'draft')
        self.assertIn('Дирекция ИБ', generate.call_args_list[1].args[0])

    def test_invalid_long_clarification_gets_one_safe_retry(self):
        first = {'status':'clarify', 'clarification':'Уточните ' * 50, 'claims':[]}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[first, self.candidate, {'supported':True}]) as generate:
            result = local_model.make_draft('Кто подписывает?', self.hits)
        self.assertEqual(result['status'], 'draft')
        self.assertIn('предыдущее уточнение', generate.call_args_list[1].args[0].lower())

    def test_invalid_clarification_hints_only_retrieved_conditions(self):
        quote = '11.6. РП/АП запрещается начинать работы собственными силами или субподрядчиком.'
        hits = [{'text':quote, 'citations':[{'number':'11.6','quote':quote}]}]
        first = {'status':'clarify', 'clarification':'Пункт E1 содержит правило. Какое условие?', 'claims':[]}
        second = {'status':'insufficient', 'claims':[], 'clarification':''}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[first, second]) as generate:
            result = local_model.make_draft('Кто начинает работы?', hits)
        self.assertEqual(result['status'], 'insufficient')
        self.assertIn('РП/АП', generate.call_args_list[1].args[0])

    def test_too_many_claims_are_not_shown_without_a_fresh_verified_retry(self):
        first = {'status':'answer', 'clarification':'', 'claims':[self.candidate['claims'][0]] * 5}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', side_effect=[first, self.candidate, {'supported':True}]) as generate:
            result = local_model.make_draft('Кто подписывает?', self.hits)
        self.assertEqual(result['status'], 'draft')
        self.assertEqual(generate.call_count, 3)

    def test_exception_and_following_approval_cannot_be_dropped(self):
        quote = '8.4. Работы запрещены. Исключение – наличие гарантийного письма и согласование директора.'
        bad = [{'text':'Работы запрещены.', 'references':[{'quote':quote}]}]
        partial = [{'text':'Исключение – гарантийное письмо.', 'references':[{'quote':quote}]}]
        self.assertFalse(local_model.preserves_known_qualifiers(bad))
        self.assertFalse(local_model.preserves_known_qualifiers(partial))
        after = [{'text':'Работы только после согласования.', 'references':[{'quote':'8.6. После получения подтверждения работы могут быть начаты только после согласования.'}]}]
        self.assertFalse(local_model.preserves_known_qualifiers(after))
        scope = {'quote':'8.4. Работы без подписанного договора и согласованной сметы запрещены.'}
        self.assertFalse(local_model.preserves_known_qualifiers([{'text':'Работы без договора запрещены.', 'references':[scope]}]))

    def test_exception_from_unrelated_source_does_not_satisfy_check(self):
        a = {'quote':'2.4. Оценка не используется в конкурсе за исключением RFI.'}
        b = {'quote':'4.1. Исключение RFI описано в другом порядке.'}
        claims = [{'text':'Оценка не используется в конкурсе.', 'references':[a]},
                  {'text':'Исключение RFI указано отдельно.', 'references':[b]}]
        self.assertFalse(local_model.preserves_known_qualifiers(claims))

    def test_rejects_omitted_roles_or_work_scope(self):
        ref = {'quote':'11.6. При отсутствии сметы РП/АП запрещается начинать работы (собственными силами или субподрядчиком)!'}
        unsafe = [{'text':'При отсутствии сметы нельзя начинать работы.', 'references':[ref]}]
        partial = [{'text':'РП и АП запрещено начинать работы без сметы.', 'references':[ref]}]
        valid = [{'text':'РП и АП при отсутствии сметы запрещено начинать работы собственными силами или субподрядчиком.', 'references':[ref]}]
        self.assertFalse(local_model.preserves_known_qualifiers(unsafe))
        self.assertFalse(local_model.preserves_known_qualifiers(partial))
        self.assertTrue(local_model.preserves_known_qualifiers(valid))
        hints = local_model.qualifier_retry_hints(unsafe)
        self.assertIn('РП/АП', hints)
        self.assertIn('собственными силами или субподрядчиком', hints)

    def test_answer_without_information_and_clarification(self):
        for candidate, expected in [({'status':'insufficient'}, 'insufficient'),
                                    ({'status':'clarify','clarification':'Какое подразделение?'}, 'clarify')]:
            with self.subTest(expected=expected), patch.dict(os.environ, self.env), \
                 patch('local_model.verify_local_model'), patch('local_model._generate', return_value=candidate):
                self.assertEqual(local_model.make_draft('Вопрос', self.hits)['status'], expected)

    def test_clarification_does_not_expose_internal_ids_or_statements(self):
        self.assertTrue(local_model.valid_clarification('Укажите подразделение?'))
        for text in ('Пункт E2 не содержит ответа. Уточните?', 'Пункт E2 содержит ответ',
                     'Процедура запрещена. Какие условия?', 'Укажите [E2]?', 'Без знака вопроса'):
            self.assertFalse(local_model.valid_clarification(text))

    def test_explicit_single_sentence_ban_gets_a_scoped_cited_answer(self):
        quote = '3.1. При отсутствии согласованной заявки АП/РП запрещается проводить проверку (собственными силами или подрядчиком)!'
        evidence = [{'id':'E1', 'point':'3.1', 'source':1, 'citation_index':1, 'quote':quote}]
        answer = local_model.structured_prohibition('Можно ли проводить проверку при отсутствии согласованной заявки?', evidence)
        self.assertEqual(answer['method'], 'rule')
        self.assertIn('АП/РП', answer['claims'][0]['text'])
        self.assertIn('собственными силами или подрядчиком', answer['claims'][0]['text'])
        self.assertIn('отсутствии согласованной заявки', answer['claims'][0]['text'])
        self.assertEqual(answer['claims'][0]['references'][0]['quote'], quote)

    def test_structured_ban_rejects_negation_unrelated_details_and_exceptions(self):
        quote = '3.1. При отсутствии согласованной заявки АП/РП запрещается проводить проверку (собственными силами или подрядчиком)!'
        ref = {'id':'E1', 'point':'3.1', 'source':1, 'citation_index':1, 'quote':quote}
        self.assertIsNone(local_model.structured_prohibition('Можно ли не проводить проверку при отсутствии согласованной заявки?', [ref]))
        self.assertIsNone(local_model.structured_prohibition('Можно ли проводить проверку при отсутствии согласованной заявки за плату?', [ref]))
        exception = {'id':'E2','point':'3.2','source':1,'citation_index':2,
                     'quote':'3.2. Исключение при отсутствии согласованной заявки допускается по решению директора.'}
        self.assertIsNone(local_model.structured_prohibition('Можно ли проводить проверку при отсутствии согласованной заявки?', [ref, exception]))
        self.assertIsNone(local_model.structured_prohibition('Можно ли проводить проверку при отсутствии согласованной заявки?', [ref, ref.copy()]))

    def test_exception_prompts_for_a_source_linked_clarification(self):
        quote = '8.4. Работы команды без договора и сметы запрещены. Исключение – наличие гарантии и согласование директора.'
        ref = {'id':'E1', 'point':'8.4', 'source':1, 'citation_index':1, 'quote':quote}
        result = local_model.structured_exception_clarification('Можно ли начать работы без договора и сметы?', [ref])
        self.assertEqual(result['status'], 'clarify')
        self.assertIn('наличие гарантии и согласование директора', result['question'])
        self.assertEqual(result['references'][0]['quote'], quote)
        self.assertIn('Добавьте уточнение', result['message'])
        self.assertIsNone(local_model.structured_exception_clarification('Можно ли начать работы без договора и сметы за дополнительную плату?', [ref]))
        self.assertIsNone(local_model.structured_exception_clarification('Можно ли начать работы без договора и сметы?', [ref, ref.copy()]))

    def test_followup_is_not_mistaken_for_a_new_exception_question(self):
        quote = '8.4. Работы команды без договора и сметы запрещены. Исключение – наличие гарантии и согласование директора.'
        hits = [{'text':quote, 'citations':[{'number':'8.4','quote':quote}]}]
        candidate = {'status':'insufficient','claims':[], 'clarification':''}
        with patch.dict(os.environ, self.env), patch('local_model.verify_local_model'), \
             patch('local_model._generate', return_value=candidate) as generate:
            result = local_model.make_draft('Можно ли начать работы без договора и сметы?', hits,
                                            clarification='Гарантия есть')
        self.assertEqual(result['status'], 'insufficient')
        self.assertIn('Гарантия есть', generate.call_args_list[0].args[0])
        self.assertIn('не является источником правил', generate.call_args_list[0].args[0])

    def test_source_linked_exception_requires_unambiguous_user_confirmation(self):
        quote = '8.4. Работы команды без договора и сметы запрещены. Исключение – наличие гарантии и согласование директора.'
        ref = {'id':'E1', 'point':'8.4', 'source':1, 'citation_index':1, 'quote':quote}
        question = 'Можно ли начать работы без договора и сметы?'
        result = local_model.structured_confirmed_exception(question, 'Да', [ref])
        self.assertEqual(result['status'], 'draft')
        self.assertIn('На основании вашего уточнения', result['claims'][0]['text'])
        self.assertEqual(result['claims'][0]['references'][0]['quote'], quote)
        for text in ('нет', 'не знаю', 'да, но согласование отсутствует', 'да, только письмо есть'):
            self.assertIsNone(local_model.structured_confirmed_exception(question, text, [ref]))

    def test_only_pinned_local_model_is_allowed(self):
        valid = {'models':[{'name':local_model.MODEL, 'digest':'a'*64, 'size':123}]}
        with patch.dict(os.environ, self.env), patch('local_model._request', return_value=valid):
            local_model.verify_local_model()
        for metadata in ({'models':[]}, {'models':[{'name':local_model.MODEL,'digest':'b'*64,'size':123}]},
                         {'models':[{'name':local_model.MODEL,'digest':'a'*64,'size':123,'remote_model':'remote'}]}):
            with self.subTest(metadata=metadata), patch.dict(os.environ, self.env), patch('local_model._request', return_value=metadata), self.assertRaises(local_model.LocalModelError):
                local_model.verify_local_model()

    def test_model_selection_is_restricted_to_known_loopback_services(self):
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':'qwen2.5:7b-instruct'}):
            self.assertEqual(local_model.model_config(), ('qwen2.5:7b-instruct', 11437))
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':'remote:cloud'}), self.assertRaises(local_model.LocalModelError):
            local_model.model_config()

    def test_qwen3_uses_non_thinking_mode_for_measured_comparison(self):
        response = {'response':'{}','done':True}
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':'qwen3:8b'}), \
             patch('local_model._request', return_value=response) as request:
            local_model._generate('test', {'type':'object'}, 5)
        self.assertEqual(local_model.LOCAL_MODELS['qwen3:8b'], 11438)
        self.assertFalse(request.call_args.args[2]['think'])

    def test_compact_verdict_preserves_true_and_false(self):
        schema = {'type':'object', 'properties':{'supported':{'type':'boolean'}}, 'required':['supported']}
        for value in (True, False):
            for model in (local_model.QWEN3_HEAD_Q8, 'qwen3-four-regulations:8b'):
                compact = model == local_model.QWEN3_HEAD_Q8
                body = json.dumps(value if compact else {'supported':value})
                with self.subTest(model=model, value=value), patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':model}), \
                     patch('local_model._request', return_value={'done':True, 'response':body}) as req:
                    self.assertEqual(local_model._generate('verify', schema, 5), {'supported':value})
                    self.assertEqual(req.call_args.args[2]['format'], {'type':'boolean'} if compact else schema)

    def test_compact_verdict_rejects_malformed_confirmations(self):
        schema = {'type':'object', 'properties':{'supported':{'type':'boolean'}}, 'required':['supported']}
        for response in ('"true"', '1', '{"supported":true}', 'null', 'true later'):
            with self.subTest(response=response), patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':local_model.QWEN3_HEAD_Q8}), \
                 patch('local_model._request', return_value={'done':True, 'response':response}), self.assertRaises(local_model.LocalModelError):
                local_model._generate('verify', schema, 5)

    def test_compact_selection_only_accepts_the_provided_point_or_none(self):
        schema = {'type':'object', 'properties':{'point':{'type':'string', 'enum':['none','E1']}}, 'required':['point']}
        for value in ('E1', 'none', 'E2', {'point':'E1'}, None):
            with self.subTest(value=value), patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':local_model.QWEN3_HEAD_Q8, 'ASSISTANT_QWEN_COMPACT_CONTEXT':'1'}), \
                 patch('local_model._request', return_value={'done':True, 'response':json.dumps(value)}) as req:
                if value in ('E1', 'none'):
                    self.assertEqual(local_model._generate('select', schema, 5), {'point':value})
                else:
                    with self.assertRaises(local_model.LocalModelError):
                        local_model._generate('select', schema, 5)
                self.assertEqual(req.call_args.args[2]['format'], schema['properties']['point'])

    def test_standard_point_selection_keeps_original_schema_even_on_smaller_weights(self):
        schema = {'type':'object', 'properties':{'point':{'type':'string','enum':['none','E1']}}, 'required':['point']}
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL_NAME':local_model.QWEN3_HEAD_Q8, 'ASSISTANT_QWEN_COMPACT_CONTEXT':'0'}), \
             patch('local_model._request', return_value={'done':True, 'response':'{"point":"E1"}'}) as req:
            self.assertEqual(local_model._generate('select', schema, 5), {'point':'E1'})
            self.assertEqual(req.call_args.args[2]['format'], schema)

    def test_abbreviated_copy_check_requires_identical_text_and_single_source(self):
        ref = {'point':'1.1', 'quote':self.quote}
        body = self.quote.removeprefix('1.1. ')
        check = local_model._exact_copied_point
        candidate = {'copied_point':True}
        self.assertTrue(check(candidate, [{'references':[ref], 'text':body}]))
        self.assertFalse(check(candidate, [{'references':[ref], 'text':body.replace('юрист','АМ')}]))
        self.assertFalse(check(candidate, [{'references':[ref,ref], 'text':body}]))
        self.assertFalse(check({}, [{'references':[ref], 'text':body}]))

    def test_runner_measurements_are_per_stage_and_missing_values_stay_missing(self):
        usage = dict(calls=0, input_tokens=0, output_tokens=0, unknown_calls=0)
        result = dict(done=True, response='{}', load_duration=0, total_duration=500, eval_duration=True,
                      prompt_eval_duration=-1, prompt_eval_count=20, eval_count=3)
        with patch.object(local_model._USAGE, 'current', usage, create=True), \
             patch('local_model._request', side_effect=[result, local_model.LocalModelError('timeout')]):
            local_model._timed_generate('select', 'query', {'type':'object'}, 5)
            with self.assertRaises(local_model.LocalModelError):
                local_model._timed_generate('verify', 'query', {'type':'object'}, 5)
        first, second = usage['stages']
        self.assertEqual(first['runner'], {'load_duration':0, 'total_duration':500})
        self.assertEqual(second['runner'], {})
        self.assertEqual(second['unknown_calls'], 1)
        self.assertFalse(second['completed'])


if __name__ == '__main__':
    unittest.main()
