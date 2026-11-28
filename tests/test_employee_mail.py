import os
import sqlite3
import unittest
from email.message import EmailMessage
from unittest.mock import patch

import employee_mail as mail
from quality_mail import MailConfig
from quality_inbox import InboxConfig
from app import Handler
from retrieval import missing_condition

BOT='assistant@example.test'
EMP='employee@example.test'
SMTP=MailConfig('mail',465,'ssl','login','secret',BOT,'')
IMAP=InboxConfig('mail',993,'login','secret','INBOX')
QUOTE='1.1. Акт подписывает руководитель проекта.'


def message(text,mid='<q1@example.test>',parent='',sender=EMP):
    m=EmailMessage()
    m['From']=sender
    m['To']=BOT
    m['Subject']='Вопрос'
    m['Message-ID']=mid
    if parent:
        m['In-Reply-To']=parent
    m.set_content(text)
    return m


class Mailbox:
    def __init__(self):
        self.items=[]
        self.validity=b'1'
    def __call__(self,*args,**kwargs): return self
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def login(self,*args): pass
    def select(self,name,readonly): assert readonly; return 'OK',[]
    def response(self,name): return name,[self.validity]
    def uid(self,op,*args):
        if op=='search':
            return 'OK',[' '.join(str(i+1) for i in range(len(self.items))).encode()]
        assert op=='fetch' and 'PEEK' in args[1]
        return 'OK',[(b'',self.items[int(args[0])-1].as_bytes())]


class MailFlow(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        mail.setup(self.db)
        self.addCleanup(self.db.close)
        self.box=Mailbox()
        self.sent=[]
    def send(self,c,m):
        self.sent.append(m)
        return 'accepted'
    def poll(self,api):
        mail.collect(self.db,IMAP,BOT,{EMP},self.box)
        mail.process_queue(self.db,SMTP,{EMP},api,self.send)

    def test_chat_copy_only_after_approval_and_once(self):
        mail.setup_chat_notifications(self.db)
        self.db.execute('CREATE TABLE app_settings(key TEXT, value TEXT)')
        self.db.execute("INSERT INTO app_settings VALUES ('employee_mail_enabled','1')")
        self.db.execute('INSERT INTO chat_notifications(ticket,recipient) VALUES(?,?)', ('t',EMP))
        answer = dict(status='approved', text='Строка 1.\nСтрока 2.', point='23.1', title='Регламент',
                      source_url='', reviewer='Служба качества', approved_at='2026-11-28')
        def notify(ticket, reply):
            return mail.send_chat_approval(self.db, ticket, reply, lambda: SMTP, {EMP}.__contains__)
        with patch('employee_mail.deliver', side_effect=self.send):
            notify('t', {'status':'unverified'})
            notify('no-consent', answer)
            self.assertFalse(self.sent)
            self.assertEqual(notify('t', answer), 'accepted')
            notify('t', answer)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]['To'], EMP)
        self.assertIn(answer['text'], self.sent[0].get_content())
        self.assertIn('23.1', self.sent[0].get_content())

    def test_two_mail_turns_and_literal_source(self):
        calls=[]
        def chat(path,req):
            calls.append(req)
            if req['department']=='all':
                return {'clarification':{'question':'Какое подразделение?','options':[{'label':'Техническая дирекция'}]}}
            return {'results':[{'title':'Регламент ТД','source_url':'https://wiki.example.test/r','citations':[dict(quote=QUOTE,number='1.1')]}],
                    'model_answer':dict(status='draft',claims=[dict(text='Акт подписывает руководитель проекта.',references=[dict(source=1,point='1.1',quote=QUOTE)])])}
        self.box.items.append(message('Кто подписывает акт?'))
        self.poll(chat)
        first=self.sent[0]
        self.assertEqual(first['In-Reply-To'],'<q1@example.test>')
        self.assertIn('Какое подразделение?',first.get_content())
        self.box.items.append(message('Техническая дирекция\n\n> Какое подразделение?', '<q2@example.test>',first['Message-ID']))
        self.poll(chat)
        self.box.validity=b'2'
        self.poll(chat)
        self.assertEqual(len(self.sent),2)
        second=self.sent[-1]
        self.assertEqual((second['To'],second['In-Reply-To']),(EMP,'<q2@example.test>'))
        self.assertIn(first['Message-ID'],second['References'])
        self.assertIn(QUOTE,second.get_content())
        self.assertIn('Регламент ТД, п. 1.1 — https://wiki.example.test/r',second.get_content())
        self.assertEqual(calls[-1]['department'],'technical')
        self.assertEqual(calls[-1]['question'],calls[0]['question'])

    def test_gap_ticket_then_only_published_text(self):
        tickets=[]
        def api(path,obj):
            if path=='search':
                return dict(model_answer=dict(status='insufficient',route='quality'))
            tickets.append(obj)
            return {'request':{'status':'accepted'}}
        self.box.items.append(message('Какой адрес сотрудника ДБРЦТ?'))
        self.poll(api)
        self.assertIn(tickets[0]['id'],self.sent[0].get_content())
        mail.process_followups(self.db,SMTP,{EMP},lambda *args:{'unverified_replies':1},self.send)
        self.assertEqual(len(self.sent),1)
        self.db.execute('UPDATE followups SET checked=0')
        reviewed=dict(status='approved',text='Утверждённое разъяснение.',title='Документ',point='3.1',
                      source_url='',reviewer='Эксперт',approved_at='2026-01-02')
        mail.process_followups(self.db,SMTP,{EMP},lambda *args:{'approved_answer':reviewed},self.send)
        self.assertEqual(self.sent[-1]['In-Reply-To'],'<q1@example.test>')
        self.assertIn('Утверждённое разъяснение.',self.sent[-1].get_content())
        self.assertEqual(self.db.execute('SELECT state FROM followups').fetchone()[0],'accepted')

    def test_sender_filter_loops_reply_to_and_cross_sender_context(self):
        self.box.items.append(message('Кто подписывает акт?'))
        self.box.items[0]['Reply-To']='other@example.test'
        for hdr,value in [('Auto-Submitted','auto-replied'),('List-Id','list'),('Precedence','bulk')]:
            m=message('цитата',mid='<auto@example.test>');m[hdr]=value
            self.box.items.append(m)
        self.box.items.append(message('а','<spam@example.test>',sender='external@example.test'))
        self.poll(lambda *a:{'model_answer':dict(status='clarify',question='Уточните этап.')})
        self.assertEqual([x['To'] for x in self.sent],[EMP])
        other='other@example.test'
        self.box.items.append(message('Новый вопрос','<x@example.test>',self.sent[0]['Message-ID'],other))
        mail.collect(self.db,IMAP,BOT,{EMP,other},self.box)
        calls=[]
        def api(path,obj): calls.append(obj);return dict(model_answer=dict(status='support',message='Помощь'))
        mail.process_queue(self.db,SMTP,{EMP,other},api,self.send)
        self.assertEqual(calls[0]['question'],'Новый вопрос')
        self.assertFalse(calls[0]['clarification'])

    def test_html_only_replies_exclude_quoted_history(self):
        m=message('отдел')
        m.set_content('<html><body><p>ДБРЦТ</p><blockquote>старый вопрос</blockquote></body></html>', subtype='html')
        self.assertEqual(mail.parse_letter(m.as_bytes(),BOT,{EMP}).text,'ДБРЦТ')

    def test_context_and_unknown_department(self):
        p=dict(question='Кто это согласует?',context='',department='all',step='context')
        item=mail.Letter(EMP,'<a@host>','','','План работ')
        calls=[]
        def api(path,req):
            calls.append(req)
            return {'model_answer':{'status':'support','message':'Обратитесь в службу поддержки'}}
        mail.respond(item,p,api)
        self.assertEqual((calls[0]['question'],calls[0]['clarification']),('Кто это согласует?','План работ'))
        self.assertTrue(missing_condition(p['question']))
        self.assertFalse(missing_condition(p['question'].rstrip('?')+' План работ'))
        p['step']='department'
        item.text='Не знаю'
        result=mail.respond(item,p,lambda *a:{'request':{'status':'uncertain'}})
        self.assertIn('подтвердить не удалось',result['answer'])

    def test_scope_and_invalid_message(self):
        m=mail.Letter(EMP,'<m@host>','','','???')
        support=mail.respond(m,None,lambda path,r:Handler._search_payload(r['question'],[],True,'all'))
        self.assertIn('службу поддержки',support['answer'])
        m.text='Нет'
        result=mail.respond(m,dict(step='scope',question='Вопрос',department='all',context=''),lambda *a:self.fail())
        self.assertIn('руководителю',result['answer'])

    def test_no_retry_after_ambiguous_delivery(self):
        self.box.items.append(message('Что?'))
        mail.collect(self.db,IMAP,BOT,{EMP},self.box)
        mail.process_queue(self.db,SMTP,{EMP},lambda *a:{},lambda *a:'uncertain')
        mail.process_queue(self.db,SMTP,{EMP},lambda *a:self.fail(),lambda *a:self.fail())
        self.assertEqual(self.db.execute('SELECT state FROM letters').fetchone()[0],'uncertain')

    def test_incomplete_or_wrong_citation_withholds_claim(self):
        data={'model_answer':dict(status='draft',claims=[dict(text='Необоснованная роль',references=[dict(source=1,point='3.1',quote='чужой пункт')])]),'results':[dict(citations=[])]}
        body,_=mail.render(data)
        self.assertNotIn('Необоснованная роль',body)

    def test_separate_email_configuration(self):
        with patch.dict(os.environ, {'EMPLOYEE_SMTP_HOST':'example.test','EMPLOYEE_SMTP_USERNAME':'user',
                                    'EMPLOYEE_SMTP_PASSWORD':'secret','EMPLOYEE_MAIL_FROM':BOT},clear=True):
            self.assertEqual(MailConfig.from_environment('EMPLOYEE',recipient_required=False).sender,BOT)

    def test_legal_followup_never_escalates_to_quality_by_mistake(self):
        msg=mail.Letter(EMP,'<law@test>','','','Не знаю')
        state=dict(step='legal_context',question='Как по закону?',department='all',context='')
        result=mail.respond(msg,state,lambda *a:self.fail())
        self.assertIn('юридическую службу',result['answer'])
        self.assertFalse(result['ticket'])
