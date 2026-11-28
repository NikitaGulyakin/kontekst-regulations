import hashlib
import http.client
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4

import app


class AppIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_path, cls.old_port = app.DB_PATH, app.PORT
        cls.server = app.ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        app.PORT = cls.server.server_port
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        app.DB_PATH, app.PORT = cls.old_path, cls.old_port

    def setUp(self):
        self.mode = patch.dict(os.environ, {'ASSISTANT_CORPUS_MODE': 'development'})
        self.mode.start()
        self.temp = tempfile.TemporaryDirectory()
        app.DB_PATH = Path(self.temp.name) / 'test.sqlite3'
        app.clear_search_cache()
        app.init_db()
        self.conn = http.client.HTTPConnection('127.0.0.1', app.PORT, timeout=5)

    def tearDown(self):
        self.conn.close()
        app.clear_search_cache()
        self.temp.cleanup()
        self.mode.stop()

    def request(self, method, path, body=None, headers=None):
        self.conn.request(method, path, body, headers or {})
        response = self.conn.getresponse()
        return response.status, response.read(), response.getheaders()

    def upload(self, filename='test.txt', text='Агентский договор подписывает генеральный директор.', **fields):
        boundary = 'boundary' + uuid4().hex
        body = b''
        for key, value in fields.items():
            body += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode('utf-8')
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode('utf-8')
        body += text.encode('utf-8') if isinstance(text, str) else text
        body += f'\r\n--{boundary}--\r\n'.encode()
        status, data, _ = self.request('POST', '/api/documents', body, {'Content-Type': 'multipart/form-data; boundary=' + boundary})
        return status, json.loads(data)

    def search(self, **kwargs):
        status, data, _ = self.request('POST', '/api/search', json.dumps(kwargs, ensure_ascii=False).encode(), {'Content-Type': 'application/json'})
        return status, json.loads(data)

    def set_incoming(self, enabled):
        return self.request('POST', '/api/settings/incoming-mail', json.dumps({'enabled': enabled}).encode(), {'Content-Type': 'application/json'})

    def test_rfi_clarification_keeps_the_selected_budget_provision(self):
        question = 'Какое исключение предусмотрено для RFI при использовании бюджетной оценки?'
        prohibition = 'Бюджетная оценка не может использоваться для подачи в конкурс, контрактования и определения начальной максимальной цены.'
        technical = '2.4. При предварительном расчёте используется бюджетная оценка.\n\nВажно! ' + prohibition
        self.upload('technical.txt', technical, title='Техническая дирекция')
        self.upload('dbrct.txt', '2.4. ' + prohibition.replace('в конкурс,', 'в конкурс (за исключением RFI),'),
                    title='Проектная деятельность ДБРЦТ')
        status, initial = self.search(question=question)
        self.assertEqual(status, 200)
        self.assertEqual({o['id'] for o in initial['clarification']['options']}, {'dbrct', 'technical'})
        status, selected = self.search(question=question, department='technical', generate_model=True)
        self.assertEqual(status, 200)
        self.assertEqual([hit['name'] for hit in selected['results']], ['technical.txt'])
        claim, = selected['model_answer']['claims']
        self.assertIn(prohibition, claim['text'])
        self.assertIn('исключение для RFI не указано', claim['text'])
        ref, = claim['references']
        hit = selected['results'][ref['source'] - 1]
        self.assertEqual(ref['point'], '2.4')
        self.assertEqual(ref['quote'], technical)
        self.assertEqual(hit['citations'][ref['citation_index'] - 1]['quote'], ref['quote'])
        self.assertIn(ref['quote'], hit['text'])
        self.assertFalse(app.run_search('Кто согласует RFI?', 'all', 'technical'))

    def test_presale_rfi_does_not_borrow_project_or_other_department_rules(self):
        self.upload('presale.txt', '1.1. ПА готовит предложение.',
                    title='Пресейловая деятельность Дирекции ИБ')
        self.upload('project.txt', '1.1. В проекте оформляют RFI.',
                    title='Проектная деятельность Дирекции ИБ')
        self.upload('other.txt', '2.4. Для RFI допускается бюджетная оценка.',
                    title='Проектная деятельность ДБРЦТ')
        for question in ('В каком случае при пресейле Дирекции ИБ можно не оформлять RFI?',
                         'В пресейловой деятельности ИБ можно пропустить Request for Information?'):
            with self.subTest(question=question):
                status, response = self.search(question=question, generate_model=True)
                self.assertEqual(status, 200)
                self.assertEqual(response['coverage']['searched_documents'], 1)
                self.assertEqual(response['results'], [])
                self.assertEqual(response['model_answer']['route'], 'quality')
        hits, coverage = app.run_search('Что сказано про RFI в проекте ИБ?', 'all', 'security',
                                        include_coverage=True)
        self.assertEqual(coverage['searched_documents'], 2)
        self.assertEqual([hit['name'] for hit in hits], ['project.txt'])
        hits = app.run_search('Какое исключение для RFI в ДБРЦТ?', 'all', 'dbrct')
        self.assertEqual([hit['citations'][0]['number'] for hit in hits], ['2.4'])
        self.upload('supplement.txt', '3.1. На пресейле готовят Request for Information.',
                    title='Регламент пресейла Дирекции ИБ')
        hits = app.run_search('Когда готовят RFI на пресейле ИБ?', 'all', 'security')
        self.assertEqual([hit['name'] for hit in hits], ['supplement.txt'])

    def test_employee_channel_is_separate_and_off_by_default(self):
        path = '/api/settings/employee-mail'
        self.assertEqual(json.loads(self.request('GET',path)[1]), {'enabled':False})
        self.assertEqual(self.request('POST',path,b'{"enabled":true}',{'Content-Type':'application/json'})[0],200)
        info = json.loads(self.request('GET','/api/integration-status')[1])
        self.assertTrue(info['employee_mail']['enabled'])
        self.assertFalse(info['incoming_mail']['enabled'])

    def test_approved_supplement_in_normal_chat_and_mail_lookup(self):
        from quality_supplements import publish
        question='Кто согласует особый отчёт?'
        text='1.1. Отчёт согласуется в рамках проекта.'
        _,doc=self.upload('reg.txt',text,title='Проекты ДБРЦТ',status='current')
        doc=doc['document']['id']
        ticket='f'*32
        with app.connect() as db:
            db.execute("INSERT INTO quality_requests VALUES(?,?,?,'today','accepted')",(ticket,question,'Подразделение: ДБРЦТ'))
            db.execute("INSERT INTO quality_replies VALUES(?,'abc','Непроверенный ответ','today','unverified')",(ticket,))
        url='/api/quality-requests/'+ticket
        self.assertNotIn('approved_answer',json.loads(self.request('GET',url)[1]))
        def approve(body):
            with app.connect() as db:
                return publish(db,ticket,doc,'1.1',body,'Редактор')
        first=approve('Особый отчёт согласует координатор.')
        self.assertEqual(first,approve('Особый отчёт согласует координатор.'))
        second=approve('Особый отчёт согласует начальник отдела.')
        self.assertNotEqual(first,second)
        self.assertIn('clarification',self.search(question=question)[1])
        self.assertNotEqual(self.search(question=question,department='technical')[1].get('model_answer',{}).get('status'),'approved')
        data=self.search(question=question,department='dbrct',generate_model=True)[1]
        answer=data['model_answer']
        self.assertEqual((answer['text'],answer['point'],answer['document_id']),('Особый отчёт согласует начальник отдела.','1.1',doc))
        self.assertNotIn('answer',data)
        self.assertFalse(data['results'])
        self.assertEqual(answer,json.loads(self.request('GET',url)[1])['approved_answer'])
        with app.connect() as db:
            db.execute("UPDATE documents SET content_sha256='changed' WHERE id=?",(doc,))
        self.assertNotIn('approved_answer',json.loads(self.request('GET',url)[1]))

    def test_supplement_applies_only_to_the_reviewed_context(self):
        from quality_supplements import publish,find
        _,doc=self.upload('r.txt','1.1. Сотрудник закрывает этап.',title='Регламент технической дирекции')
        doc=doc['document']['id']
        with app.connect() as db:
            db.execute("INSERT INTO quality_requests VALUES('test','Кто согласует?','Уточнение пользователя: акт ОПЭ','today','accepted')")
        with app.connect() as db:
            with self.assertRaises(ValueError):
                publish(db,'test',doc,'9.9','Оператор','Редактор')
        with app.connect() as db:
            publish(db,'test',doc,'1.1','Оператор','Редактор')
        with app.connect() as db:
            for clarification in ('','договор'):
                self.assertIsNone(find(db,'Кто согласует?','technical','all',clarification))
            self.assertEqual(find(db,'Кто согласует?','technical','all','акт ОПЭ')['model_answer']['text'],'Оператор')

    def test_unknown_department_reuses_approved_rfi_ticket_and_point(self):
        from quality_supplements import publish
        question = 'Какое исключение предусмотрено для RFI при использовании бюджетной оценки?'
        point = '2.4. Бюджетная оценка не может использоваться для подачи в конкурс (за исключением RFI).'
        _, doc = self.upload('dbrct.txt', point, title='Проектная деятельность ДБРЦТ')
        _, tech = self.upload('technical.txt', '2.4. Бюджетная оценка не может использоваться для подачи в конкурс.',
                              title='Техническая дирекция')
        ticket = 'b' * 32
        body = 'Для ДБРЦТ исключение для RFI относится к подаче в конкурс.'
        with app.connect() as db:
            db.execute("INSERT INTO quality_requests VALUES(?,?,?,'today','accepted')", (ticket,question,''))
            db.execute("INSERT INTO quality_replies VALUES(?,'abc',?,'today','unverified')", (ticket,body))

        def clarification():
            status, data = self.search(question=question, department='all')
            self.assertEqual(status, 200)
            return data['clarification']

        self.assertNotIn('approved_for_unknown', clarification())
        with app.connect() as db:
            publish(db, ticket, doc['document']['id'], '2.4', body, 'Редактор')
        approved = clarification()['approved_for_unknown']
        receipt = json.loads(self.request('GET','/api/quality-requests/' + ticket)[1])
        self.assertEqual(approved, receipt['approved_answer'])
        self.assertEqual((approved['text'], approved['point'], approved['document_id']),
                         (body, '2.4', doc['document']['id']))
        with app.connect() as db:
            db.execute("INSERT INTO quality_requests VALUES('second',?,?,'today','accepted')",
                       (question, 'Подразделение: Техническая дирекция'))
        with app.connect() as db:
            publish(db, 'second', tech['document']['id'], '2.4', 'Исключение не указано.', 'Редактор')
        self.assertNotIn('approved_for_unknown', clarification())

    def test_public_law_and_corporate_signer_use_separate_sources(self):
        self.upload('contract.txt','2.1. Договор с субподрядчиком подписывает РП.',title='Регламент ДБРЦТ')
        q='Сколько экземпляров трудового договора нужно по закону и кто у нас подписывает его?'
        public=dict(status='source',title='Статья 67. Форма трудового договора',message='Проверена публикация',jurisdiction='РФ')
        with patch('app.legal_search.lookup',return_value=public) as external:
            status,data=self.search(question=q,generate_model=True)
            self.assertEqual(status,200)
            self.assertEqual(data['legal'],public)
            self.assertIn('трудовой договор',data['corporate_question'])
            self.assertFalse(data['results'])
            self.assertEqual(data['model_answer']['status'],'insufficient')
            self.assertEqual(external.call_count,1)
            _,data=self.search(question='Кто подписывает трудовой договор?',clarification='Внутри компании',generate_model=True)
            self.assertNotIn('legal',data)
            self.assertFalse(data['results'])
            self.assertEqual(external.call_count,1)

    def test_static_assets_and_empty_list(self):
        for path in ('/', '/static/app.js', '/static/style.css', '/api/documents'):
            self.assertEqual(self.request('GET', path)[0], 200, path)
        status, body, _ = self.request('GET', '/api/documents')
        self.assertEqual(json.loads(body)['documents'], [])

    def test_integration_status_does_not_expose_credentials_or_make_connections(self):
        self.upload()
        secret = 'test-private-password'
        with patch.dict(os.environ, {'QUALITY_SMTP_PASSWORD': secret}), \
             patch('app.MailConfig.from_environment', return_value=object()), \
             patch('app.send_question') as send:
            status, raw, _ = self.request('GET', '/api/integration-status')
        self.assertEqual(status, 200)
        self.assertNotIn(secret, raw.decode())
        send.assert_not_called()
        data = json.loads(raw)
        self.assertEqual(data['corpus'], {'mode': 'development', 'state': 'development', 'loaded': 1, 'required': None})
        self.assertEqual(data['mail'], {'state': 'configured', 'connection_checked': False})
        self.assertEqual(data['confluence']['state'], 'not_implemented')
        with patch.dict(os.environ, {'ASSISTANT_CORPUS_MODE': 'restricted', 'ASSISTANT_CORPUS_MANIFEST': ''}), \
             patch('app.MailConfig.from_environment', side_effect=app.MailConfigurationError('missing')):
            status, raw, _ = self.request('GET', '/api/integration-status')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['corpus']['state'], 'configuration_required')
        self.assertEqual(json.loads(raw)['mail']['state'], 'not_configured')

    def test_department_selection_returns_complete_estimate_rule(self):
        question = 'Можно ли начать работы без согласованной сметы?'
        ib = '5.1. При отсутствии согласованной сметы начинать работы запрещается.'
        td = '6.2. Без согласованной сметы работы выполняться не могут. Исключение допускается по письменному согласованию.'
        self.assertEqual(self.upload('ib.txt', ib, title='Дирекция ИБ')[0], 201)
        self.assertEqual(self.upload('tech.txt', td, title='Техническая дирекция')[0], 201)
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL': '1'}):
            _, first = self.search(question=question, department='all', generate_model=True)
            self.assertEqual({opt['id'] for opt in first['clarification']['options']}, {'security','technical'})
            for dept, expected in [('security', ib), ('technical', td)]:
                _, result = self.search(question=question, department=dept, generate_model=True)
                answer = result['model_answer']
                self.assertEqual(answer['claims'][0]['text'], expected)
                self.assertEqual(answer['claims'][0]['references'][0]['quote'], expected)
                self.assertEqual(answer['usage']['calls'], 0)

    def test_site_work_uses_the_assigned_actor_and_only_that_point(self):
        duty = '5.2. АП осуществляет работу на сайте проекта согласно Инструкции по работе с системой управления проектами.'
        text = '5.1. РП предоставляет доступ к сайту проекта.\n\n' + duty
        self.assertEqual(self.upload('ib.txt', text, title='Дирекция ИБ')[0], 201)
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL': '1'}):
            _, result = self.search(question='У нас в проекте ИБ кто ведёт работы на сайте проекта по инструкции КСУП?',
                                    generate_model=True)
        claims = result['model_answer']['claims']
        self.assertEqual([claim['text'] for claim in claims], [duty])
        self.assertEqual([ref['point'] for ref in claims[0]['references']], ['5.2'])
        self.assertEqual(result['model_answer']['usage']['calls'], 0)

    def test_complete_condition_with_unfinished_actor_list(self):
        premise = 'В случае недоступности экспертизы'
        team = 'команда управления проектом (Руководитель проекта'
        rule = f'6.3. {premise} {team}, Архитектор проекта) выбирает исполнителя.'
        self.assertEqual(self.upload('tech.txt', rule, title='Техническая дирекция')[0], 201)
        question = f'Что прдеусмотрено {premise.lower()} {team}?'
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL': '1'}):
            _, result = self.search(question=question, department='technical', generate_model=True)
        claim = result['model_answer']['claims'][0]
        self.assertEqual(claim['text'], rule)
        self.assertEqual([ref['point'] for ref in claim['references']], ['6.3'])
        _, incomplete = self.search(question='Что предусмотрено в случае недоступности экспертизы (при условии?',
                                    department='technical', generate_answer=True)
        self.assertEqual(incomplete['model_answer']['status'], 'clarify')
        second = f'7.1. {premise} {team}, Инженер) обращается в другой отдел.'
        self.assertEqual(self.upload('tech2.txt', second, title='Техническая дирекция')[0], 201)
        _, ambiguous = self.search(question=question, department='technical', generate_answer=True)
        self.assertEqual(ambiguous['model_answer']['status'], 'clarify')

    def test_search_result_limit_is_validated(self):
        for i in range(7):
            self.assertEqual(self.upload(filename=f'{i}.txt', text=f'Агентский договор подписывает директор номер {i}.')[0], 201)
        question = 'Кто подписывает агентский договор?'
        for limit in (3, 5, 10):
            status, data = self.search(question=question, limit=limit)
            self.assertEqual(status, 200)
            self.assertEqual(len(data['results']), min(limit, 7))
        for limit in (0, 4, 100, True, '5'):
            self.assertEqual(self.search(question=question, limit=limit)[0], 400)

    def test_number_lookup_disambiguates_sources_and_uses_the_selected_title(self):
        red = '1.2. Расписание проверки публикуется раз в неделю.'
        blue = '1.2. Расписание проверки составляет дежурный сотрудник.'
        for filename, title, text in [('red.txt','Утренний регламент ИБ',red),
                                      ('blue.txt','Вечерний регламент ИБ',blue)]:
            self.assertEqual(self.upload(filename, text, title=title)[0], 201)
        q = 'Покажите п. 1.2?'
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL':'1'}):
            _, first = self.search(question=q, department='security', generate_model=True)
            self.assertEqual(first['model_answer']['status'], 'clarify')
            self.assertIn('Вечерний регламент ИБ', first['model_answer']['question'])
            _, chosen = self.search(question=q, department='security', generate_model=True,
                                    clarification='Вечерний регламент ИБ')
            answer = chosen['model_answer']
            self.assertEqual(answer['claims'][0]['text'], blue)
            self.assertEqual(answer['claims'][0]['references'][0]['point'], '1.2')
            self.assertEqual(answer['usage']['calls'], 0)
            for absent in ['Покажите п. 1.20?', 'Покажите пункт 1.2 регламента «Другой документ»?']:
                _, missing = self.search(question=absent, department='security', generate_model=True)
                self.assertEqual(missing['results'], [])
                self.assertEqual(missing['model_answer']['status'], 'insufficient')

    def test_scoped_start_requires_both_actor_and_method_in_complete_prohibition(self):
        full = '6.3. При отсутствии согласованной сметы РП/АП запрещается начинать выполнение работ (собственными силами или субподрядчиком)!'
        self.assertEqual(self.upload('rule.txt', full, title='Дирекция ИБ')[0], 201)
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL': '1'}):
            for role, method in [('АП', 'субподрядчиком'), ('РП', 'своими силами')]:
                q = f'При отсутствии согласованной сметы {role} вправе начинать работы {method}?'
                _, result = self.search(question=q, department='security', generate_model=True)
                answer = result['model_answer']
                self.assertEqual(answer['claims'][0]['text'], full)
                self.assertEqual(answer['usage']['calls'], 0)
        index = app.SearchIndex([{'id':'one', 'name':'source', 'text':full.replace('РП/АП','АП')}])
        self.assertFalse(index.scoped_employee_rule('При отсутствии согласованной сметы РП вправе начать работы своими силами?'))
        index = app.SearchIndex([{'id':'one', 'name':'source', 'text':full.replace(' или субподрядчиком','')}])
        self.assertFalse(index.scoped_employee_rule('При отсутствии согласованной сметы АП вправе начать работы субподрядчиком?'))
        exception = '6.4. При отсутствии согласованной сметы в виде исключения работы допускаются по письменному согласованию.'
        index = app.SearchIndex([{'id':'one', 'name':'source', 'text':full + '\n\n' + exception}])
        self.assertFalse(index.scoped_employee_rule('При отсутствии согласованной сметы АП вправе начать работы субподрядчиком?'))

    def test_shared_point_clarifies_department_and_resolves_followup(self):
        for name, title, duty in [('tech', 'Регламент Технической дирекции', 'обновляет план'),
                                  ('security', 'Регламент Дирекции ИБ', 'проверяет расчёт'),
                                  ('dbrct', 'Регламент ДБРЦТ', 'подписывает акт')]:
            self.upload(name + '.txt', '8.2. Руководитель ' + duty + '.', title=title)
        q = 'О чём говорится в п. 8.2?'
        status, result = self.search(question=q, limit=3, generate_answer=True, generate_model=True)
        self.assertEqual(status, 200)
        self.assertEqual({item['id'] for item in result['clarification']['options']}, {'technical', 'security', 'dbrct'})
        self.assertEqual(len(result['results']), 3)
        self.assertNotIn('answer', result)
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL': '1'}):
            _, follow_up = self.search(question=q, department='technical', limit=3, generate_model=True)
        ref = follow_up['model_answer']['claims'][0]['references'][0]
        self.assertEqual((ref['point'], ref['quote']), ('8.2', '8.2. Руководитель обновляет план.'))

    def test_scoped_quote_requires_original_document_and_exact_point(self):
        phrase = 'Техническая дирекция передаёт расписание дежурному.'
        primary, other = 'Утренний регламент ИБ', 'Вечерний регламент ИБ'
        self.assertEqual(self.upload('morning.txt', '1.2. ' + phrase + '\n\n1.20. Расписание утверждает директор.', title=primary)[0], 201)
        self.assertEqual(self.upload('evening.txt', '1.2. Расписание утверждает директор.', title=other)[0], 201)
        with patch.dict(os.environ, {'ASSISTANT_LOCAL_MODEL': '1'}):
            for point, title, present in [('1.2', primary, True), ('1.20', primary, False),
                                          ('1.2', other, False), ('1.2', 'Неизвестный документ', False)]:
                with self.subTest(point=point, title=title):
                    q = f'В пункте {point} регламента «{title}» дословно написано «{phrase}»?'
                    status, result = self.search(question=q, department='all', generate_model=True)
                    self.assertEqual(status, 200)
                    answer = result['model_answer']
                    if present:
                        ref = answer['claims'][0]['references'][0]
                        self.assertEqual((ref['point'], ref['quote']), ('1.2', '1.2. ' + phrase))
                        self.assertEqual(answer['usage']['calls'], 0)
                    else:
                        self.assertEqual(result['results'], [])
                        self.assertEqual(answer['status'], 'insufficient')

    def test_number_lookup_returns_full_long_paragraph_and_handles_list_intro(self):
        paragraph = '7.3. ' + 'Сотрудник отмечает присутствие. ' * 35 + 'Проверку завершает координатор.'
        text = paragraph + '\n\n7.4. Порядок содержит следующие шаги:\n\nПервый шаг.'
        self.assertEqual(self.upload('rules.txt', text, title='Дирекция ИБ')[0], 201)
        _, found = self.search(question='Откройте пункт 7.3', department='security', generate_answer=True)
        self.assertIn(paragraph, found['answer'])
        self.assertEqual(found['answer_reference']['point'], '7.3')
        _, intro = self.search(question='Откройте пункт 7.4', department='security', generate_answer=True)
        self.assertNotIn('answer', intro)
        self.assertIn('перечень', intro['model_answer']['message'])

    def test_search_reports_effective_filters_even_with_no_results(self):
        status, data = self.search(question='Кто подписывает договор в ИБ?', status='current', limit=3)
        self.assertEqual(status, 200)
        self.assertEqual(data['results'], [])
        self.assertEqual(data['filters'], {'status': 'current', 'department': 'security', 'limit': 3})

    def test_restricted_corpus_filters_unapproved_files_and_rebuilds_from_original(self):
        texts = [f'Регламент {i}. Агентский договор подписывает директор номер {i}.' for i in range(5)]
        ids = []
        for i, text in enumerate(texts):
            status, result = self.upload(filename=f'doc{i}.txt', text=text)
            self.assertEqual(status, 201)
            ids.append(result['document']['id'])
        manifest = Path(self.temp.name) / 'approved.json'
        hashes = [hashlib.sha256(text.encode()).hexdigest() for text in texts]
        manifest.write_text(json.dumps({'sha256': hashes[:4]}))
        with patch.dict(os.environ, {'ASSISTANT_CORPUS_MODE': 'restricted', 'ASSISTANT_CORPUS_MANIFEST': str(manifest)}):
            status, raw, _ = self.request('GET', '/api/documents')
            self.assertEqual(status, 200)
            self.assertEqual({x['id'] for x in json.loads(raw)['documents']}, set(ids[:4]))
            self.assertEqual(self.request('GET', '/api/documents/' + ids[4] + '/file')[0], 404)
            self.assertEqual(self.request('DELETE', '/api/documents/' + ids[4])[0], 404)
            self.assertEqual(self.upload(filename='other.txt', text='Посторонний регламент')[0], 400)
            self.assertEqual(self.upload(filename='copy.txt', text=texts[0], allow_duplicate='true')[0], 409)
            with sqlite3.connect(app.DB_PATH) as db:
                db.execute('UPDATE documents SET text=? WHERE id=?', ('Секретная выдуманная информация.', ids[0]))
            status, found = self.search(question='Кто подписывает агентский договор?')
            self.assertEqual(status, 200)
            self.assertTrue(found['results'])
            self.assertNotIn(ids[4], {r['document_id'] for r in found['results']})
            self.assertTrue(all('выдуманная' not in r['text'] for r in found['results']))
            with sqlite3.connect(app.DB_PATH) as db:
                db.execute('UPDATE documents SET original=? WHERE id=?', (b'changed', ids[0]))
            self.assertEqual(self.search(question='Кто подписывает агентский договор?')[0], 503)
            with sqlite3.connect(app.DB_PATH) as db:
                db.execute('UPDATE documents SET original=? WHERE id=?', (texts[0].encode(), ids[0]))
            manifest.write_text(json.dumps({'sha256': hashes[1:]}))
            _, found = self.search(question='Кто подписывает агентский договор?')
            self.assertNotIn(ids[0], {r['document_id'] for r in found['results']})
            self.assertIn(ids[4], {r['document_id'] for r in found['results']})
            manifest.write_text(json.dumps({'sha256': hashes[:3]}))
            self.assertEqual(self.search(question='Кто подписывает агентский договор?')[0], 503)

    def test_restricted_mode_requires_manifest_and_all_four_originals(self):
        with patch.dict(os.environ, {'ASSISTANT_CORPUS_MODE': 'restricted', 'ASSISTANT_CORPUS_MANIFEST': ''}):
            self.assertEqual(self.request('GET', '/api/documents')[0], 503)
            self.assertEqual(self.search(question='Кто подписывает договор?')[0], 503)
        manifest = Path(self.temp.name) / 'approved.json'
        manifest.write_text(json.dumps({'sha256': [hashlib.sha256(str(i).encode()).hexdigest() for i in range(4)]}))
        with patch.dict(os.environ, {'ASSISTANT_CORPUS_MODE': 'restricted', 'ASSISTANT_CORPUS_MANIFEST': str(manifest)}):
            self.assertEqual(self.search(question='Кто подписывает договор?')[0], 503)

    def test_verified_extraction_reused_across_filters_then_invalidated(self):
        texts = [f'Регламент {i}. Агентский договор подписывает директор номер {i}.' for i in range(4)]
        for i, text in enumerate(texts):
            self.assertEqual(self.upload(filename=f'{i}.txt', text=text, status='current')[0], 201)
        manifest = Path(self.temp.name) / 'approved.json'
        manifest.write_text(json.dumps({'sha256': [hashlib.sha256(text.encode()).hexdigest() for text in texts]}))
        with patch.dict(os.environ, {'ASSISTANT_CORPUS_MODE': 'restricted', 'ASSISTANT_CORPUS_MANIFEST': str(manifest)}), \
             patch('app.extract_document', wraps=app.extract_document) as extract:
            self.assertEqual(self.search(question='Кто подписывает агентский договор?', status='all')[0], 200)
            self.assertEqual(extract.call_count, 4)
            self.assertEqual(self.search(question='Кто подписывает агентский договор?', status='current')[0], 200)
            self.assertEqual(extract.call_count, 4)
            with sqlite3.connect(app.DB_PATH) as db:
                db.execute("UPDATE documents SET version='2' WHERE name='0.txt'")
            self.assertEqual(self.search(question='Кто подписывает агентский договор?', status='all')[0], 200)
            self.assertEqual(extract.call_count, 8)
    def test_manifest_preparation_refuses_duplicates_and_overwrite(self):
        files = []
        for i in range(4):
            path = Path(self.temp.name) / f'{i}.txt'
            path.write_text(f'Синтетический файл {i}')
            files.append(str(path))
        output = Path(self.temp.name) / 'manifest.json'
        cmd = [sys.executable, str(app.ROOT / 'prepare_corpus_manifest.py'), '--output', str(output)]
        self.assertNotEqual(subprocess.run(cmd + [files[0]] * 4, capture_output=True).returncode, 0)
        self.assertFalse(output.exists())
        self.assertEqual(subprocess.run(cmd + files, capture_output=True).returncode, 0)
        stored = output.read_text()
        self.assertEqual(len(json.loads(stored)['sha256']), 4)
        self.assertNotEqual(subprocess.run(cmd + files, capture_output=True).returncode, 0)
        self.assertEqual(output.read_text(), stored)

    def test_end_to_end_metadata_download_and_delete(self):
        text = 'Агентский договор подписывает генеральный директор.'
        status, data = self.upload(text=text, title='Порядок', version='2', status='current', effective_from='2025-01-01', owner='Юрист', source_url='https://example.org/rule')
        self.assertEqual(status, 201)
        doc = data['document']
        status, result = self.search(question='Кто подписывает агентский договор?', status='current')
        self.assertEqual(status, 200)
        self.assertEqual(len(result['results']), 1)
        self.assertEqual(result['results'][0]['document_id'], doc['id'])
        self.assertEqual(result['results'][0]['version'], '2')
        self.assertEqual(result['results'][0]['source_url'], 'https://example.org/rule')
        status, body, headers = self.request('GET', '/api/documents/' + doc['id'] + '/file')
        self.assertEqual(status, 200)
        self.assertEqual(body, text.encode())
        self.assertIn('attachment', dict(headers)['Content-Disposition'])
        self.assertEqual(self.request('DELETE', '/api/documents/' + doc['id'])[0], 200)
        self.assertEqual(self.search(question='Кто подписывает агентский договор?')[1]['results'], [])
        self.assertEqual(self.request('GET', '/api/documents/' + doc['id'] + '/file')[0], 404)

    def test_mismatched_action_does_not_produce_result(self):
        self.upload()
        self.assertEqual(self.search(question='Кто расторгает агентский договор?')[1]['results'], [])

    def test_multi_contract_question_does_not_present_one_extract_as_complete(self):
        self.upload(filename='agent.txt', text='Агентский договор подписывает директор.')
        self.upload(filename='hr.txt', text='Трудовой договор подписывает начальник отдела кадров.')
        status, result = self.search(question='Кто подписывает агентский и трудовой договоры?', generate_answer=True)
        self.assertEqual(status, 200)
        self.assertEqual(len(result['results']), 2)
        self.assertNotIn('answer', result)
        self.assertIn('каждого', result['answer_warning'])

    def test_multi_contract_question_warns_when_one_source_is_missing(self):
        self.upload(filename='agent.txt', text='Агентский договор подписывает директор.')
        status, result = self.search(question='Кто подписывает агентский и трудовой договоры?', generate_answer=True)
        self.assertEqual(status, 200)
        self.assertEqual(len(result['results']), 1)
        self.assertNotIn('answer', result)
        self.assertIn('каждого', result['answer_warning'])

    def test_department_clarification_and_selection(self):
        self.assertEqual(self.upload(filename='one.txt', title='Регламент ДБРЦТ', text='Агентский договор подписывает генеральный директор.')[0], 201)
        self.assertEqual(self.upload(filename='two.txt', title='Регламент Дирекции ИБ', text='Агентский договор подписывает руководитель дирекции.')[0], 201)
        question = 'Кто подписывает агентский договор?'
        status, data = self.search(question=question, generate_answer=True)
        self.assertEqual(status, 200)
        self.assertEqual({x['id'] for x in data['clarification']['options']}, {'dbrct', 'security'})
        self.assertNotIn('answer', data)
        status, data = self.search(question=question, department='security')
        self.assertEqual(status, 200)
        self.assertTrue(data['results'])
        self.assertEqual({r['department'] for r in data['results']}, {'security'})
        _, data = self.search(question='Кто подписывает агентский договор в ИБ?')
        self.assertTrue(data['results'])
        self.assertEqual({r['department'] for r in data['results']}, {'security'})
        self.assertEqual(self.search(question='Кто подписывает агентский договор в ИБ?', department='dbrct')[0], 400)
        self.assertEqual(self.search(question=question, department='unknown')[0], 400)

    def test_close_scoring_department_is_not_hidden_by_many_results_from_one_department(self):
        hits = ([{'department':'dbrct', 'score':10-i*.1, 'id':i} for i in range(8)] +
                [{'department':'security', 'score':8.2, 'id':8}, {'department':'technical', 'score':3, 'id':9}])
        chosen = app.diversify_departments(hits, 5)
        self.assertEqual([item['id'] for item in chosen], [0, 1, 2, 3, 8])
        self.assertNotIn('technical', {item['department'] for item in chosen})

    def test_low_scoring_department_does_not_displace_relevant_results(self):
        hits = ([{'department':'dbrct', 'score':10-i*.1, 'id':i} for i in range(5)] +
                [{'department':'security', 'score':1, 'id':5}])
        self.assertEqual(app.diversify_departments(hits, 5), hits[:5])

    def test_api_asks_for_department_when_one_document_dominates_top_results(self):
        for i in range(7):
            text = f'Агентский договор подписывает директор направления. Дополнительное положение номер {i}.'
            self.assertEqual(self.upload(filename=f'dbrct-{i}.txt', title='Регламент ДБРЦТ', text=text)[0], 201)
        self.assertEqual(self.upload(filename='z-security.txt', title='Регламент Дирекции ИБ',
            text='Агентский договор подписывает директор направления. Дополнительное положение номер 90.')[0], 201)
        status, result = self.search(question='Кто подписывает агентский договор?', generate_answer=True)
        self.assertEqual(status, 200)
        self.assertEqual({option['id'] for option in result['clarification']['options']}, {'dbrct', 'security'})
        self.assertIn('security', {item['department'] for item in result['results']})
        self.assertNotIn('answer', result)
        status, selected = self.search(question='Кто подписывает агентский договор?', department='security')
        self.assertEqual(status, 200)
        self.assertEqual({item['department'] for item in selected['results']}, {'security'})

    def test_filter_excludes_unknown_outdated_and_future(self):
        self.upload(status='unknown')
        self.upload(status='outdated', allow_duplicate='true')
        self.upload(status='current', effective_from='2999-01-01', allow_duplicate='true')
        self.assertEqual(self.search(question='Кто подписывает агентский договор?', status='current')[1]['results'], [])
        self.assertGreater(len(self.search(question='Кто подписывает агентский договор?', status='all')[1]['results']), 0)

    def test_coverage_reports_when_filters_exclude_sources(self):
        self.upload(filename='current.txt', status='current')
        self.upload(filename='unknown.txt', text='Сотрудник создаёт новую заявку.', status='unknown')
        status, filtered = self.search(question='Кто отклоняет заявку?', status='current')
        self.assertEqual(status, 200)
        self.assertEqual(filtered['results'], [])
        self.assertEqual(filtered['coverage'], {'searched_documents': 1, 'available_documents': 2})
        _, all_docs = self.search(question='Кто отклоняет заявку?', status='all')
        self.assertEqual(all_docs['coverage'], {'searched_documents': 2, 'available_documents': 2})

    def test_filter_excludes_expired_and_includes_end_date(self):
        today = date.today()
        yesterday = (today - timedelta(days=1)).isoformat()
        today_str = today.isoformat()
        _, expired = self.upload(filename='expired.txt', status='current', effective_until=yesterday)
        _, expires_today = self.upload(filename='today.txt', status='current', effective_until=today_str, allow_duplicate='true')
        _, later = self.upload(filename='open.txt', status='current', allow_duplicate='true')
        results = self.search(question='Кто подписывает агентский договор?', status='current')[1]['results']
        ids = {r['document_id'] for r in results}
        self.assertNotIn(expired['document']['id'], ids)
        self.assertIn(expires_today['document']['id'], ids)
        self.assertIn(later['document']['id'], ids)
        self.assertEqual(next(r['effective_until'] for r in results if r['document_id'] == expires_today['document']['id']), today_str)
        self.assertIn(expired['document']['id'], {r['document_id'] for r in self.search(question='Кто подписывает агентский договор?', status='all')[1]['results']})

    def test_invalid_metadata_and_files(self):
        self.assertEqual(self.upload(source_url='javascript:alert(1)')[0], 400)
        self.assertEqual(self.upload(source_url='https://user:pass@example.org/')[0], 400)
        self.assertEqual(self.upload(effective_from='2026-19-99')[0], 400)
        self.assertEqual(self.upload(effective_until='2026-19-99')[0], 400)
        self.assertEqual(self.upload(effective_from='2026-02-01', effective_until='2026-01-31')[0], 400)
        self.assertEqual(self.upload(effective_from='2026-02-01', effective_until='2026-02-01')[0], 201)
        self.assertEqual(self.upload(status='bogus')[0], 400)
        self.assertEqual(self.upload(filename='bad.docx', text=b'bad')[0], 400)
        self.assertEqual(self.upload(filename='bad.exe', text=b'bad')[0], 400)

    def test_cross_origin_and_host_rejected(self):
        self.assertEqual(self.request('GET', '/api/documents', headers={'Host': 'evil.example'})[0], 403)
        self.assertEqual(self.request('POST', '/api/search', b'{}', {'Content-Type': 'application/json', 'Origin': 'https://evil.example'})[0], 403)

    def test_quality_request_requires_mail_configuration(self):
        payload = {'id':'a'*32, 'question':'Кто отвечает за проверку?', 'context':''}
        with patch('app.MailConfig.from_environment', side_effect=app.MailConfigurationError('not configured')):
            status, raw, _ = self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type':'application/json'})
        self.assertEqual(status, 503)
        self.assertIn('не отправлено', json.loads(raw)['error'])
        with sqlite3.connect(app.DB_PATH) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM quality_requests').fetchone()[0], 0)

    def test_quality_request_is_sent_once_and_status_not_overstated(self):
        payload = {'id':'b'*32, 'question':'Кто отвечает за проверку?', 'context':'Направление ИБ'}
        with patch('app.MailConfig.from_environment', return_value=object()), patch('app.send_question', return_value='accepted') as sender:
            first = self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type':'application/json'})
            second = self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type':'application/json'})
        self.assertEqual(first[0], 201)
        self.assertEqual(second[0], 200)
        self.assertEqual(json.loads(first[1])['request']['status'], 'accepted')
        sender.assert_called_once()
        status, raw, _ = self.request('GET', '/api/quality-requests/' + payload['id'])
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)['request']['status'], 'accepted')
        payload['question'] = 'Другой вопрос'
        status, _, _ = self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type':'application/json'})
        self.assertEqual(status, 409)

    def test_chat_email_requires_explicit_consent_and_preserves_ticket_choice(self):
        def submit(ticket, **fields):
            data = dict(id=ticket, question='Кто отвечает за проверку?', **fields)
            return self.request('POST', '/api/quality-requests', json.dumps(data).encode(),
                                {'Content-Type':'application/json'})[0]
        with patch.dict(os.environ, {'EMPLOYEE_MAIL_ALLOW':'employee@example.test'}), \
                patch('app.MailConfig.from_environment', return_value=object()), \
                patch('app.send_question', return_value='accepted') as sender:
            self.assertEqual(submit('a'*32, notification_email='employee@example.test'), 201)
            self.assertEqual(submit('b'*32, notify_by_email=True, notification_email='employee@example.test'), 400)
            with app.connect() as db:
                db.execute("UPDATE app_settings SET value='1' WHERE key='employee_mail_enabled'")
            for invalid in ('', 'bad', 'other@example.test', 'a@b.test\r\nCc: c@d.test'):
                self.assertEqual(submit('b'*32, notify_by_email=True, notification_email=invalid), 400)
            opt_in = dict(notify_by_email=True, notification_email='employee@example.test')
            self.assertEqual(submit('b'*32, **opt_in), 201)
            self.assertEqual(submit('b'*32, **opt_in), 200)
            self.assertEqual(submit('b'*32), 409)
            self.assertEqual(submit('a'*32, **opt_in), 409)
            self.assertEqual(sender.call_count, 2)
        with app.connect() as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT ticket, recipient FROM chat_notifications')],
                             [('b'*32, 'employee@example.test')])

    def test_quality_ambiguous_error_is_not_retried(self):
        payload = {'id':'c'*32, 'question':'Вопрос по регламенту'}
        with patch('app.MailConfig.from_environment', return_value=object()), patch('app.send_question', side_effect=OSError('unknown')) as sender:
            status, raw, _ = self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type':'application/json'})
            self.assertEqual(status, 201)
            self.assertEqual(json.loads(raw)['request']['status'], 'uncertain')
            self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type':'application/json'})
            sender.assert_called_once()

    def test_simultaneous_retries_reserve_only_one_email(self):
        payload = json.dumps({'id': 'd' * 32, 'question': 'Кто подписывает документ?'}, ensure_ascii=False).encode()
        sending = threading.Event()
        release = threading.Event()
        results = []
        def send(*args):
            sending.set()
            if not release.wait(3):
                raise TimeoutError('test timeout')
            return 'accepted'
        def first_request():
            connection = http.client.HTTPConnection('127.0.0.1', app.PORT, timeout=5)
            try:
                connection.request('POST', '/api/quality-requests', payload, {'Content-Type': 'application/json'})
                response = connection.getresponse()
                results.append((response.status, json.loads(response.read())))
            finally:
                connection.close()
        with patch('app.MailConfig.from_environment', return_value=object()), patch('app.send_question', side_effect=send) as sender:
            worker = threading.Thread(target=first_request)
            worker.start()
            try:
                self.assertTrue(sending.wait(3))
                status, raw, _ = self.request('POST', '/api/quality-requests', payload, {'Content-Type': 'application/json'})
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)['request']['status'], 'sending')
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results[0][0], 201)
            self.assertEqual(results[0][1]['request']['status'], 'accepted')
            sender.assert_called_once()

    def test_quality_reply_sync_is_idempotent_and_never_publishes_unverified_text(self):
        request_id = 'e' * 32
        payload = {'id': request_id, 'question': 'Кто подписывает акт?'}
        with patch('app.MailConfig.from_environment', return_value=object()), patch('app.send_question', return_value='accepted'):
            self.assertEqual(self.request('POST', '/api/quality-requests', json.dumps(payload, ensure_ascii=False).encode(), {'Content-Type': 'application/json'})[0], 201)
        candidate = {'digest': 'b' * 64, 'body': 'НЕПОДТВЕРЖДЁННЫЙ ОТВЕТ'}
        self.assertEqual(self.set_incoming(True)[0], 200)
        with patch('app.InboxConfig.from_environment', return_value=object()), patch('app.fetch_candidates', return_value=([candidate], False)):
            for _ in range(2):
                status, raw, _ = self.request('POST', '/api/quality-requests/' + request_id + '/sync')
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(raw)['unverified_replies'], 1)
                self.assertEqual(json.loads(raw)['replies'][0]['body'], 'НЕПОДТВЕРЖДЁННЫЙ ОТВЕТ')
        with sqlite3.connect(app.DB_PATH) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM quality_replies WHERE status="unverified"').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM documents').fetchone()[0], 0)
        self.assertEqual(self.search(question='НЕПОДТВЕРЖДЁННЫЙ ОТВЕТ')[1]['results'], [])
        self.assertEqual(json.loads(self.request('GET', '/api/quality-requests/' + request_id)[1])['unverified_replies'], 1)

    def test_quality_reply_sync_reports_missing_config_and_failures(self):
        request_id = 'f' * 32
        self.assertEqual(self.request('POST', '/api/quality-requests/' + request_id + '/sync')[0], 404)
        with sqlite3.connect(app.DB_PATH) as db:
            db.execute('INSERT INTO quality_requests VALUES (?,?,?,?,?)', (request_id, 'Вопрос', '', '2026-01-01', 'accepted'))
        self.assertEqual(self.set_incoming(True)[0], 200)
        with patch('app.InboxConfig.from_environment', side_effect=app.InboxConfigurationError('missing')):
            self.assertEqual(self.request('POST', '/api/quality-requests/' + request_id + '/sync')[0], 503)
        with patch('app.InboxConfig.from_environment', return_value=object()), patch('app.fetch_candidates', side_effect=app.InboxError('failed')):
            self.assertEqual(self.request('POST', '/api/quality-requests/' + request_id + '/sync')[0], 502)
        with sqlite3.connect(app.DB_PATH) as db:
            db.execute('UPDATE quality_requests SET status="rejected" WHERE id=?', (request_id,))
        self.assertEqual(self.request('POST', '/api/quality-requests/' + request_id + '/sync')[0], 409)

    def test_incoming_switch_defaults_off_and_prevents_network_access(self):
        request_id = 'a' * 32
        with sqlite3.connect(app.DB_PATH) as db:
            db.execute('INSERT INTO quality_requests VALUES (?,?,?,?,?)', (request_id, 'Вопрос', '', '2026-01-01', 'accepted'))
        self.assertFalse(json.loads(self.request('GET', '/api/integration-status')[1])['incoming_mail']['enabled'])
        with patch('app.fetch_candidates') as fetch:
            self.assertEqual(self.request('POST', '/api/quality-requests/' + request_id + '/sync')[0], 403)
            fetch.assert_not_called()
        self.assertEqual(self.set_incoming('true')[0], 400)
        self.assertEqual(self.set_incoming(True)[0], 200)
        self.assertTrue(json.loads(self.request('GET', '/api/integration-status')[1])['incoming_mail']['enabled'])
        self.assertEqual(self.set_incoming(False)[0], 200)
        with patch('app.fetch_candidates') as fetch:
            self.assertEqual(self.request('POST', '/api/quality-requests/' + request_id + '/sync')[0], 403)
            fetch.assert_not_called()

    def test_disabling_while_check_runs_does_not_save_or_expose_reply(self):
        request_id = '9' * 32
        with sqlite3.connect(app.DB_PATH) as db:
            db.execute('INSERT INTO quality_requests VALUES (?,?,?,?,?)', (request_id, 'Вопрос', '', '2026-01-01', 'accepted'))
        self.assertEqual(self.set_incoming(True)[0], 200)
        fetching, release = threading.Event(), threading.Event()
        outcome = []
        def fetch(*args):
            fetching.set()
            if not release.wait(3):
                raise TimeoutError('test timeout')
            return [{'digest': 'a'*64, 'body': 'Содержимое письма'}], False
        def request_in_thread():
            conn = http.client.HTTPConnection('127.0.0.1', app.PORT, timeout=5)
            try:
                conn.request('POST', '/api/quality-requests/' + request_id + '/sync')
                response = conn.getresponse()
                outcome.append((response.status, response.read()))
            finally:
                conn.close()
        with patch('app.InboxConfig.from_environment', return_value=object()), patch('app.fetch_candidates', side_effect=fetch):
            worker = threading.Thread(target=request_in_thread)
            worker.start()
            try:
                self.assertTrue(fetching.wait(3))
                self.assertEqual(self.set_incoming(False)[0], 200)
            finally:
                release.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
        self.assertEqual(outcome[0][0], 403)
        self.assertNotIn('Содержимое письма', outcome[0][1].decode())
        with sqlite3.connect(app.DB_PATH) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM quality_replies').fetchone()[0], 0)

    def test_stream_reports_progress_then_same_search_results(self):
        self.upload()
        body = json.dumps({'question': 'Кто подписывает агентский договор?', 'generate_answer': True}, ensure_ascii=False).encode()
        status, raw, headers = self.request('POST', '/api/search-stream', body, {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        self.assertTrue(dict(headers)['Content-Type'].startswith('text/event-stream'))
        events = [json.loads(part[6:]) for part in raw.decode().strip().split('\n\n')]
        self.assertEqual([event['type'] for event in events], ['status', 'status', 'final'])
        self.assertEqual(events[-1]['result'], self.search(question='Кто подписывает агентский договор?', generate_answer=True)[1])

    def test_stream_rejects_invalid_request_before_events(self):
        status, raw, _ = self.request('POST', '/api/search-stream', b'{}', {'Content-Type': 'application/json'})
        self.assertEqual(status, 400)
        self.assertIn('error', json.loads(raw))

    def test_model_is_skipped_for_missing_results_and_ambiguity(self):
        with patch('app.local_model.make_draft') as model:
            payload = {'results': []}
            app.Handler._add_model_answer(payload, 'Неразрешённый вопрос')
            self.assertEqual(payload['model_answer']['status'], 'insufficient')
            payload = {'results': [{'text': 'test'}], 'clarification': {'question': 'Какое подразделение?'}}
            app.Handler._add_model_answer(payload, 'Вопрос')
            self.assertNotIn('model_answer', payload)
            model.assert_not_called()

    def test_model_receives_the_selected_department_context(self):
        payload = {'results':[{'text':'Документ'}], 'filters':{'department':'technical'}}
        with patch('app.local_model.make_draft', return_value={'status':'insufficient'}) as model:
            app.Handler._add_model_answer(payload, 'Кто отвечает?')
        self.assertEqual(model.call_args.kwargs['department_context'], 'Техническая дирекция')

    def test_model_receives_user_clarification_as_separate_context(self):
        self.upload(text='1.1. Агентский договор подписывает директор.')
        with patch('app.local_model.make_draft', return_value={'status':'insufficient'}) as model:
            status, _ = self.search(question='Кто подписывает агентский договор?', generate_model=True,
                                    clarification='Есть доверенность')
        self.assertEqual(status, 200)
        self.assertEqual(model.call_args.args[0], 'Кто подписывает агентский договор?')
        self.assertEqual(model.call_args.kwargs['clarification'], 'Есть доверенность')
        status, _ = self.search(question='Вопрос?', generate_model=True, clarification='x' * 1001)
        self.assertEqual(status, 400)

    def test_opt_in_usage_aggregates_without_questions_or_source_text(self):
        self.upload(text='1.1. Агентский договор подписывает директор.')
        usage = {'model':'llama3.1:8b','calls':2,'input_tokens':100,'output_tokens':25,
                 'unknown_calls':0,'complete':True,'elapsed_ms':123}
        with patch.dict(os.environ, {'ASSISTANT_USAGE_METRICS':'1'}), \
             patch('app.local_model.make_draft', return_value={'status':'insufficient','usage':usage}):
            status, _ = self.search(question='Кто подписывает агентский договор?', generate_model=True)
            self.assertEqual(status, 200)
            status, raw, _ = self.request('GET','/api/model-usage')
        data = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertTrue(data['enabled'])
        self.assertEqual(data['items'][0]['calls'], 2)
        self.assertEqual(data['items'][0]['input_tokens'], 100)
        self.assertEqual(data['items'][0]['output_tokens'], 25)
        self.assertNotIn('Агентский договор', raw.decode())
        self.assertNotIn('подписывает', raw.decode())

    def test_metrics_failure_does_not_hide_search_results(self):
        self.upload()
        with patch('app.record_model_usage', side_effect=sqlite3.OperationalError('unavailable')):
            status, data = self.search(question='Кто подписывает агентский договор?')
        self.assertEqual(status, 200)
        self.assertTrue(data['results'])
        self.assertEqual(data['usage_storage'], 'unavailable')

    def test_missing_token_counts_remain_marked_incomplete(self):
        self.upload()
        usage = {'model':'llama3.1:8b','calls':1,'input_tokens':0,'output_tokens':0,
                 'unknown_calls':1,'complete':False,'elapsed_ms':1000}
        with patch.dict(os.environ, {'ASSISTANT_USAGE_METRICS':'1'}), \
             patch('app.local_model.make_draft', return_value={'status':'unavailable','usage':usage}):
            self.search(question='Кто подписывает агентский договор?', generate_model=True)
            _, raw, _ = self.request('GET','/api/model-usage')
        item = json.loads(raw)['items'][0]
        self.assertEqual((item['unknown_calls'],item['incomplete_requests']), (1,1))

    def test_glossary_is_separate_from_document_results(self):
        _, data = self.search(question='Что означает РП?')
        self.assertEqual(data['results'], [])
        self.assertEqual(data['glossary'][0]['term'], 'РП')
        self.assertEqual(data['glossary'][0]['meaning'], 'Руководитель проекта')
        self.assertIn('пользователем', data['glossary'][0]['source'])

    def test_glossary_fallback_searches_abbreviated_role_and_discloses_it(self):
        self.upload(text='1.1. РП согласует смету перед началом работ.')
        _, data = self.search(question='Что согласует руководитель проекта?')
        self.assertTrue(data['results'])
        self.assertEqual(data['results'][0]['corrections'].get('руководитель проекта'), 'РП')
        self.assertIn('РП согласует смету', data['results'][0]['text'])

    def test_role_paraphrase_retrieves_conclusion_not_only_signing(self):
        self.upload(text='14.1. За заключение договоров с субподрядчиками отвечает РП.')
        _, data = self.search(question='Кто заключает договор с субподрядчиками и какую роль играет руководитель проекта?')
        self.assertTrue(data['results'])
        self.assertIn('14.1.', data['results'][0]['text'])

    def test_disclosed_customer_fallback_retrieves_possible_source(self):
        self.upload(text='1.5. Заявка на пресейл должна быть инициирована не менее чем за 3 рабочих дня до подачи предложения заказчику.')
        _, data = self.search(question='За какой срок нужно подать пресейл-заявку до предложения клиенту?')
        self.assertTrue(data['results'])
        self.assertEqual(data['results'][0]['corrections'].get('клиенту'), 'заказчику')
        self.assertIn('1.5.', data['results'][0]['text'])

    def test_model_stream_reports_progress_before_final(self):
        self.upload(text='8.4. Агентский договор подписывает директор.')
        body = json.dumps({'question': 'Кто подписывает агентский договор?', 'generate_model': True}, ensure_ascii=False).encode()
        with patch('app.local_model.make_draft', return_value={'status': 'insufficient', 'message': 'Нет ответа'}) as model:
            status, raw, _ = self.request('POST', '/api/search-stream', body, {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        events = [json.loads(part[6:]) for part in raw.decode().strip().split('\n\n')]
        self.assertEqual([event['type'] for event in events], ['status', 'status', 'status', 'final'])
        self.assertEqual(events[-1]['result']['model_answer']['status'], 'insufficient')
        model.assert_called_once()

    def test_extractive_answer_is_a_verbatim_source_quotation(self):
        text = 'Агентский договор подписывает генеральный директор.'
        self.upload(text=text)
        status, data = self.search(question='Кто подписывает агентский договор?', generate_answer=True)
        self.assertEqual(status, 200)
        self.assertIn(text, data['answer'])
        self.assertIn('[1]', data['answer'])
        self.assertTrue(data['results'])

    def test_numbered_citation_links_to_actual_source_content(self):
        text = '8.4. Агентский договор подписывает директор.\n\n8.5. При отсутствии доверенности договор не подписывается.'
        self.upload(text=text, title='Регламент', version='2', source_url='https://example.org/rule')
        status, data = self.search(question='Кто подписывает агентский договор?', generate_answer=True)
        self.assertEqual(status, 200)
        result = data['results'][0]
        self.assertEqual(result['source_url'], 'https://example.org/rule')
        self.assertEqual(result['version'], '2')
        self.assertEqual([entry['number'] for entry in result['citations']], ['8.4', '8.5'])
        self.assertTrue(all(entry['quote'] in result['text'] and entry['quote'] in text for entry in result['citations']))
        self.assertTrue(data['answer'].endswith(' [1]'))

    def test_document_brackets_are_not_treated_as_own_citations(self):
        self.upload(text='Агентский договор подписывает директор согласно пункту [99].')
        status, data = self.search(question='Кто подписывает агентский договор?', generate_answer=True)
        self.assertEqual(status, 200)
        self.assertIn('пункту [99]', data['answer'])
        self.assertTrue(data['answer'].endswith(' [1]'))

    def test_extractive_answer_has_no_network_dependency(self):
        result = [{'text': 'Тестовый фрагмент.'}]
        with patch('socket.create_connection', side_effect=AssertionError('Не должно быть сетевых запросов')), \
             patch('socket.socket.connect', side_effect=AssertionError('Не должно быть сетевых запросов')):
            answer, warning = app.generate_answer('Вопрос', result)
        self.assertIsNone(warning)
        self.assertIn('Тестовый фрагмент.', answer)

    def test_pdf_extract_search_and_answer_without_network(self):
        from document_processing import extract_document
        from retrieval import search
        original = (Path(__file__).parent / 'fixtures' / 'sample.pdf').read_bytes()
        with patch('socket.create_connection', side_effect=AssertionError('Сетевой вызов')), \
             patch('socket.socket.connect', side_effect=AssertionError('Сетевой вызов')):
            text = extract_document('sample.pdf', original)['text']
            found = search('financial department approves payment', [{'id': '1', 'name': 'sample.pdf', 'text': text}])
            answer, warning = app.generate_answer('financial department approves payment', found)
        self.assertTrue(found)
        self.assertIn('[1]', answer)
        self.assertIsNone(warning)

    def test_cited_expired_source_displays_warning(self):
        self.upload(status='current', effective_from='2020-01-01', effective_until='2020-12-31', version='1')
        status, data = self.search(question='Кто подписывает агентский договор?', generate_answer=True)
        self.assertEqual(status, 200)
        self.assertIn('истёк', data['answer_warning'])
        self.assertIn('[1]', data['answer'])

    def test_answer_without_valid_citations_is_hidden(self):
        self.upload()
        for answer in ('Контроль.', 'Неверная ссылка [99].'):
            with patch('app.generate_answer', return_value=(answer, None)):
                status, data = self.search(question='Кто подписывает агентский договор?', generate_answer=True)
            self.assertEqual(status, 200)
            self.assertNotIn('answer', data)
            self.assertIn('скрыта', data['answer_warning'])
            self.assertTrue(data['results'])

    def test_no_answer_without_results(self):
        _, data = self.search(question='Квантовый реактор', generate_answer=True)
        self.assertEqual(data['results'], [])
        self.assertIn('Недостаточно', data['answer_warning'])

    def test_duplicate_bytes_are_blocked_but_explicit_copies_are_allowed(self):
        status, first = self.upload(filename='first.txt', title='Регламент')
        self.assertEqual(status, 201)
        self.assertEqual(first['document']['same_name_count'], 0)
        status, duplicate = self.upload(filename='renamed.txt', title='Иной заголовок')
        self.assertEqual(status, 409)
        self.assertEqual(duplicate['code'], 'duplicate')
        self.assertEqual(duplicate['existing_document']['id'], first['document']['id'])
        self.assertEqual(duplicate['existing_document']['title'], 'Регламент')
        status, copied = self.upload(filename='renamed.txt', title='Копия', allow_duplicate='true')
        self.assertEqual(status, 201)
        self.assertNotEqual(copied['document']['id'], first['document']['id'])
        status, _ = self.upload(filename='bad.txt', allow_duplicate='yes')
        self.assertEqual(status, 400)
        # Deleting one copy still leaves the other protected against duplicates.
        self.assertEqual(self.request('DELETE', '/api/documents/' + first['document']['id'])[0], 200)
        status, duplicate = self.upload(filename='third.txt')
        self.assertEqual(status, 409)
        self.assertEqual(duplicate['existing_document']['id'], copied['document']['id'])
        self.assertEqual(self.request('DELETE', '/api/documents/' + copied['document']['id'])[0], 200)
        self.assertEqual(self.upload(filename='third.txt')[0], 201)

    def test_same_filename_with_different_content_is_allowed(self):
        status, _ = self.upload(filename='reglament.txt', text='Первая редакция регламента.')
        self.assertEqual(status, 201)
        status, data = self.upload(filename='reglament.txt', text='Вторая редакция регламента.')
        self.assertEqual(status, 201)
        self.assertEqual(data['document']['same_name_count'], 1)
        status, body, _ = self.request('GET', '/api/documents')
        documents = json.loads(body)['documents']
        self.assertEqual([d['same_name_count'] for d in documents], [1, 1])

    def test_legacy_duplicate_migration_keeps_all_existing_rows(self):
        old = Path(self.temp.name) / 'legacy-duplicates.sqlite3'
        contents = 'Агентский договор подписывает генеральный директор.'.encode()
        with sqlite3.connect(old) as db:
            db.execute('CREATE TABLE documents (id TEXT PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL, original BLOB)')
            db.execute('INSERT INTO documents VALUES (?, ?, ?, ?, ?)', ('a'*32, 'one.txt', contents.decode(), '2025-01-01', contents))
            db.execute('INSERT INTO documents VALUES (?, ?, ?, ?, ?)', ('b'*32, 'two.txt', contents.decode(), '2025-01-02', contents))
            db.execute('INSERT INTO documents VALUES (?, ?, ?, ?, ?)', ('c'*32, 'no-original.txt', 'Старый текст', '2025-01-03', None))
        app.DB_PATH = old
        app.clear_search_cache()
        app.init_db()
        app.init_db()  # migration is idempotent
        with sqlite3.connect(old) as db:
            rows = db.execute('SELECT id, content_sha256 FROM documents ORDER BY id').fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0][1], hashlib.sha256(contents).hexdigest())
        self.assertEqual(rows[1][1], rows[0][1])
        self.assertIsNone(rows[2][1])
        self.assertEqual(self.upload(filename='new.txt', text=contents)[0], 409)
        self.assertEqual(self.upload(filename='new.txt', text=contents, allow_duplicate='true')[0], 201)

    def test_separate_processes_serialize_duplicate_check(self):
        # Two independent server processes share one SQLite file. The writer
        # transaction must prevent both from passing the same-byte check.
        script = """import os, app
from pathlib import Path
app.DB_PATH=Path(os.environ['DUPLICATE_TEST_DB'])
app.init_db()
s=app.ThreadingHTTPServer(('127.0.0.1',0),app.Handler)
app.PORT=s.server_port
print(app.PORT, flush=True)
s.serve_forever()
"""
        env = dict(os.environ, DUPLICATE_TEST_DB=str(app.DB_PATH))
        servers = []
        try:
            for _ in range(2):
                proc = subprocess.Popen([sys.executable, '-u', '-c', script], cwd=str(app.ROOT), env=env,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                servers.append(proc)
            ports = [int(p.stdout.readline().strip()) for p in servers]
            barrier = threading.Barrier(2)
            outcomes = []
            errors = []
            def send(port, filename):
                try:
                    boundary = 'b' + uuid4().hex
                    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\nContent-Type: text/plain\r\n\r\n'.encode()
                            + 'Одинаковый документ для проверки гонки.'.encode()
                            + f'\r\n--{boundary}--\r\n'.encode())
                    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                    barrier.wait(timeout=5)
                    connection.request('POST', '/api/documents', body, {'Content-Type': 'multipart/form-data; boundary=' + boundary})
                    response = connection.getresponse()
                    outcomes.append((response.status, json.loads(response.read())))
                    connection.close()
                except Exception as exc:
                    errors.append(exc)
            threads = [threading.Thread(target=send, args=(ports[i], f'race-{i}.txt')) for i in range(2)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(timeout=15)
            self.assertFalse(errors, errors)
            self.assertEqual(sorted(status for status, _ in outcomes), [201, 409])
            winner = next(data['document']['id'] for status, data in outcomes if status == 201)
            self.assertEqual(next(data['existing_document']['id'] for status, data in outcomes if status == 409), winner)
            with sqlite3.connect(app.DB_PATH) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM documents').fetchone()[0], 1)
        finally:
            for proc in servers:
                proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                if proc.stdout: proc.stdout.close()
                if proc.stderr: proc.stderr.close()

    def test_update_document_metadata(self):
        status, data = self.upload(status='unknown')
        doc_id = data['document']['id']
        self.assertEqual(self.search(question='Кто подписывает агентский договор?', status='current')[1]['results'], [])
        self.assertTrue(self.search(question='Кто подписывает агентский договор?', status='all')[1]['results'])
        fields = {'title': 'Новый регламент', 'version': '3', 'status': 'current', 'effective_from': '2025-01-01', 'owner': 'Юрист', 'source_url': 'https://example.org/new'}
        status, result, _ = self.request('PATCH', '/api/documents/' + doc_id, json.dumps(fields, ensure_ascii=False).encode(), {'Content-Type': 'application/json'})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(result)['document']['title'], 'Новый регламент')
        self.assertEqual(self.search(question='Кто подписывает агентский договор?', status='current')[1]['results'][0]['version'], '3')
        fields['source_url'] = 'javascript:alert(1)'
        status, _, _ = self.request('PATCH', '/api/documents/' + doc_id, json.dumps(fields).encode(), {'Content-Type': 'application/json'})
        self.assertEqual(status, 400)
        self.assertEqual(self.request('PATCH', '/api/documents/' + 'a' * 32, json.dumps({**fields, 'source_url': ''}).encode(), {'Content-Type': 'application/json'})[0], 404)

    def test_cache_tracks_other_sqlite_connection_and_rollback(self):
        _, data = self.upload(status='current')
        doc_id = data['document']['id']
        query = 'Кто подписывает агентский договор?'
        self.assertEqual(len(self.search(question=query)[1]['results']), 1)
        with sqlite3.connect(app.DB_PATH) as other:
            revision = other.execute('SELECT revision FROM documents_revision WHERE id=1').fetchone()[0]
            other.execute('UPDATE documents SET text=? WHERE id=?', ('Агентский договор расторгает юрист.', doc_id))
        self.assertEqual(self.search(question=query)[1]['results'], [])
        self.assertEqual(len(self.search(question='Кто расторгает агентский договор?')[1]['results']), 1)
        with sqlite3.connect(app.DB_PATH) as other:
            self.assertGreater(other.execute('SELECT revision FROM documents_revision WHERE id=1').fetchone()[0], revision)
            before = other.execute('SELECT revision FROM documents_revision WHERE id=1').fetchone()[0]
            other.execute('DELETE FROM documents WHERE id=?', (doc_id,))
            other.rollback()
            self.assertEqual(other.execute('SELECT revision FROM documents_revision WHERE id=1').fetchone()[0], before)
        self.assertEqual(len(self.search(question='Кто расторгает агентский договор?')[1]['results']), 1)
        with sqlite3.connect(app.DB_PATH) as other:
            other.execute('DELETE FROM documents WHERE id=?', (doc_id,))
        self.assertEqual(self.search(question='Кто расторгает агентский договор?')[1]['results'], [])

    def test_legacy_patch_preserves_until_and_new_client_can_clear_it(self):
        _, data = self.upload(effective_from='2025-01-01', effective_until='2027-12-31')
        doc_id = data['document']['id']
        fields = {'title': 'Название', 'version': '', 'status': 'current', 'effective_from': '2025-01-01', 'owner': '', 'source_url': ''}
        def patch(payload):
            status, result, _ = self.request('PATCH', '/api/documents/' + doc_id, json.dumps(payload).encode(), {'Content-Type': 'application/json'})
            return status, json.loads(result)
        status, result = patch(fields)
        self.assertEqual(status, 200)
        self.assertEqual(result['document']['effective_until'], '2027-12-31')
        self.assertEqual(patch({**fields, 'effective_from': '2028-01-01'})[0], 400)
        self.assertEqual(patch({**fields, 'effective_until': '2024-12-31'})[0], 400)
        self.assertEqual(patch({**fields, 'effective_until': ''})[1]['document']['effective_until'], '')

    def test_pdf_actual_pages_are_searchable_and_original_preserved(self):
        original = (Path(__file__).parent / 'fixtures' / 'sample.pdf').read_bytes()
        status, data = self.upload(filename='sample.pdf', text=original)
        self.assertEqual(status, 201, data)
        status, result = self.search(question='financial department approves payment')
        self.assertEqual(status, 200)
        self.assertEqual(result['results'][0]['page'], 2)
        self.assertEqual(self.request('GET', '/api/documents/' + data['document']['id'] + '/file')[1], original)

    def test_old_database_migration(self):
        old = Path(self.temp.name) / 'old.sqlite3'
        with sqlite3.connect(old) as db:
            db.execute('CREATE TABLE documents (id TEXT PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)')
            db.execute('INSERT INTO documents VALUES (?, ?, ?, ?)', ('a'*32, 'old.txt', 'Агентский договор подписывает директор.', '2026-01-01'))
        app.DB_PATH = old
        app.init_db()
        status, data, _ = self.request('GET', '/api/documents')
        old_doc = json.loads(data)['documents'][0]
        self.assertEqual(status, 200)
        self.assertEqual(old_doc['status'], 'unknown')
        self.assertEqual(old_doc['effective_until'], '')
        self.assertFalse(old_doc['original_available'])
        self.assertTrue(self.search(question='Кто подписывает агентский договор?')[1]['results'])

    @unittest.skipUnless(os.name == 'posix', 'POSIX permissions are not portable')
    def test_new_data_directory_and_database_are_private(self):
        app.DB_PATH = Path(self.temp.name) / 'new-data' / 'private.sqlite3'
        app.init_db()
        self.assertEqual(app.DB_PATH.parent.stat().st_mode & 0o077, 0)
        self.assertEqual(app.DB_PATH.stat().st_mode & 0o077, 0)


if __name__ == '__main__':
    unittest.main()
