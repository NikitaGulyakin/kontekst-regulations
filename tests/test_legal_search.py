import os
import unittest
from unittest.mock import patch
import legal_search as law
from employee_mail import render

class LegalContextTests(unittest.TestCase):
    def setUp(self):
        law.CACHE.clear()
        self.addCleanup(law.CACHE.clear)

    def test_intent(self):
        cases=[
            ('В скольких экземплярах оформляется трудовой договор?', 'legal'),
            ('Какие обязательные условия у трудового договора?', 'legal'),
            ('Имеет ли право работодатель установить испытательный срок?', 'legal'),
            ('Кто подписывает агентский договор?', 'internal'),
            ('Кто подписывает трудовой договор?', 'scope_clarification'),
            ('Кто подписывает агентский и трудовой договоры?', 'internal'),
            ('Кто у нас согласует трудовой договор?', 'internal'),
            ('Где наш шаблон трудового договора?', 'internal'),
            ('РП завёл договор в CRM. Кто его утверждает?', 'internal'),
            ('Сколько экземпляров трудового договора нужно по закону и кто у нас его подписывает?', 'mixed'),
            ('Что такое агентский договор по ГК РФ?', 'legal'),
            ('Где встречается фраза «специалист Юридического департамента»?', 'internal'),
            ('Кто хранит юридически значимые документы проекта?', 'internal'),
            ('Что по закону считается юридически значимым сообщением?', 'legal'),
            ('Как получить согласие на обработку персональных данных?', 'legal'),
        ]
        for q,expected in cases:
            with self.subTest(q=q):
                self.assertEqual(law.classify(q),expected)
        self.assertEqual(law.classify('Какой автобус идёт до офиса?',requested='other'),'manager')
        self.assertEqual(law.classify(cases[0][0],requested='other'),'legal')

    def test_number_and_subject_are_checked_against_index(self):
        index={'67':('Статья 67. Форма трудового договора',[]),'70':('Статья 70. Испытание',[])}
        self.assertEqual(law.matched_article('покажите статью 70 тк рф',index,'labour'),'70')
        self.assertIsNone(law.matched_article('ст. 999 тк рф',index,'labour'))

    def test_private_question_cannot_leave_machine(self):
        book={'67':('Статья 67. Форма трудового договора',['Тестовая цитата из юридического источника.'])}
        with patch.object(law,'fetch',return_value=b'fixture') as fetch,patch.object(law,'labour_book',return_value=book):
            for secret in ('тайна123','secret@example.test'):
                result=law.lookup('Как оформить трудовой договор для '+secret+' по ст. 67 ТК РФ?')
                self.assertEqual(result['status'],'source')
                self.assertEqual(result['quote'],book['67'][1][0])
            self.assertEqual(fetch.call_args_list[0].args,(law.LABOUR_FILE,))
            self.assertEqual(fetch.call_count,1)
        with self.assertRaises(ValueError):
            law.fetch('https://unlisted.example/test')

    def test_scope_and_unavailability_fail_closed(self):
        with patch.object(law,'fetch',side_effect=OSError):
            self.assertEqual(law.lookup('Испытательный срок в Казахстане')['status'],'jurisdiction')
            self.assertEqual(law.lookup('Что требует закон от трудового договора?')['status'],'unavailable')
        with patch.dict(os.environ,ASSISTANT_LEGAL_WEB='0'),patch.object(law,'fetch') as fetch:
            self.assertEqual(law.lookup('Как оформить трудовой договор?')['status'],'offline')
            fetch.assert_not_called()

    def test_clarification_and_mixed_mail(self):
        question='Как оформить трудовой договор по закону и кто у нас согласует перевод?'
        self.assertEqual(law.corporate_part(question),'кто у нас согласует перевод')
        self.assertIn('трудовой договор',law.corporate_part('Сколько экземпляров трудового договора нужно по закону и кто у нас подписывает его?'))
        result={'status':'clarify','message':'Какой вид договора?', 'jurisdiction':'РФ'}
        self.assertEqual(render({'legal':result})[1],'legal_context')
        data={'legal':dict(result,status='source',title='Статья 67',quote='Публичный отрывок'),
              'corporate_question':'Кто согласует?', 'clarification':{'question':'Какой отдел?','options':[]}}
        text,step=render(data)
        self.assertEqual(step,'department')
        self.assertIn('Какой отдел?',text)
        self.assertIn('Публичный отрывок',text)

    def test_editorial_prompts_are_not_law(self):
        reader=law.ArticleText()
        reader.feed('<div class="document-page__content"><div><p>Какова практика суда?</p></div>'
                    '<p><a id="dst10"></a>Статья 1. Договор</p><p><a id="dst11"></a>1. Условие договора.</p></div>')
        self.assertEqual(reader.lines,['Статья 1. Договор','1. Условие договора.'])

    def test_introductory_colon_includes_the_list(self):
        book={'65':('Статья 65. Документы',['При приёме предъявляют документы:',
                                          'паспорт гражданина;', 'другой документ.','Отдельное условие.'])}
        with patch.object(law,'cached',return_value=(book,'test')):
            found=law.lookup('Какие документы предъявляют при приёме на работу?')
        self.assertEqual(found['quote'],'При приёме предъявляют документы:\nпаспорт гражданина;\nдругой документ.')

    def test_explicit_code_wins_over_the_subject(self):
        def fake(url,parser):
            if url.endswith('34661/'):
                return {'5.27':('Статья 5.27. Нарушение трудового законодательства','/document/cons_doc_LAW_34661/'+'a'*40+'/')},'test'
            return ['Нарушение трудового законодательства.'],'test'
        with patch.object(law,'cached',side_effect=fake):
            r=law.lookup('Что по ст. 5.27 КоАП РФ считается нарушением трудового законодательства?')
        self.assertEqual((r['status'],r['act'],r['article']),('source','КоАП РФ','5.27'))
