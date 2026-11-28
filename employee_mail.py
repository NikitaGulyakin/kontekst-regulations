"""Receive employee questions in a dedicated IMAP folder and reply via SMTP."""
import argparse
from contextlib import closing
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, getaddresses
import hashlib
from html.parser import HTMLParser
import imaplib
import json
import os
from pathlib import Path
import re
import sqlite3
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request

from quality_inbox import InboxConfig, MAX_MESSAGE_BYTES
from quality_mail import MailConfig, deliver, _MAIL
from retrieval import department_scopes, missing_condition

MESSAGE_ID = re.compile(r'<[a-zA-Z0-9._+%=-]{1,180}@[a-zA-Z0-9.-]{1,180}>')
LABELS = {'security':'Дирекция ИБ','technical':'Техническая дирекция','dbrct':'ДБРЦТ'}
UNKNOWN = re.compile(r'(?:не знаю|неизвестно|затрудняюсь|не могу уточнить)[.! ]*', re.I)


class MessageHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('blockquote','script','style','head'):
            self.hidden += 1
        if tag in ('p','div','br','li') and not self.hidden:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('blockquote','script','style','head') and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


@dataclass
class Letter:
    sender: str
    mid: str
    parent: str
    subject: str
    text: str


def parse_letter(raw, address, employees):
    if not raw or len(raw)>MAX_MESSAGE_BYTES:
        return None
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        def addresses(field):
            return [a.casefold() for _,a in getaddresses([str(h) for h in msg.get_all(field,[])])]
        senders = addresses('From')
        if (len(senders)!=1 or senders[0] not in employees or senders[0]==address.casefold()
                or address.casefold() not in addresses('To')+addresses('Cc')
                or str(msg.get('Auto-Submitted','no')).lower()!='no' or msg.get('List-Id')
                or str(msg.get('Precedence','')).lower() in ('bulk','list','junk')
                or msg.get_content_type()=='multipart/report' or msg.get('Return-Path')=='<>'):
            return None
        ids = msg.get_all('Message-ID',[])
        if len(ids)!=1 or not MESSAGE_ID.fullmatch(str(ids[0])):
            return None
        subj = ' '.join(str(msg.get('Subject','')).split())[:240]
        if re.search(r'\bQ-[a-f0-9]{32}\b',subj,re.I):
            return None
        refs = MESSAGE_ID.findall(str(msg.get('In-Reply-To',''))) or MESSAGE_ID.findall(str(msg.get('References','')))
        part = msg.get_body(preferencelist=('plain','html'))
        body = part.get_content() if part and part.get_content_disposition()!='attachment' else ''
        if not isinstance(body,str):
            body=''
        if part and part.get_content_type()=='text/html':
            parser=MessageHTML()
            parser.feed(body)
            body=''.join(parser.parts)
        lines=[]
        for line in body.splitlines():
            if re.match(r'^\s*(?:>|-- $|_{5,}|-{2,}\s*(?:Original Message|Исходное сообщение)|On .+ wrote:|От:|From:|.+(?:написал[аи]?|пишет):\s*$)',line,re.I):
                break
            lines.append(line)
        body=' '.join(' '.join(lines).split())
        if not body and not refs and not re.match(r'^(?:re|fw|fwd):',subj,re.I):
            body=subj
        elif not refs and subj and re.fullmatch(r'(?:здравствуйте|добрый день|спасибо)[!. ]*',body,re.I) and '?' in subj:
            body=subj
        elif not refs and subj and missing_condition(body) and not re.fullmatch(r'(?:вопрос|уточнение|без темы)[!. ]*',subj,re.I):
            body=body.rstrip('?!. ')+' — '+subj
        return Letter(senders[0],str(ids[0]),refs[-1] if refs else '',subj,body)
    except (ValueError,TypeError,UnicodeError,LookupError):
        return None


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def local_api(path, body=None):
    port=int(os.environ.get('ASSISTANT_PORT','8765'))
    url=f'http://127.0.0.1:{port}/api/'+path
    req=Request(url,None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    with build_opener(ProxyHandler({}),LocalOnly()).open(req,timeout=95) as response:
        return json.load(response)


def source_line(hit,point):
    title=hit.get('title') or hit.get('name') or 'Регламент'
    url=hit.get('source_url') or ''
    return f'{title}, п. {point}'+(' — '+url if urlsplit(url).scheme=='https' else '')


def render(data):
    legal = data.get('legal')
    if not legal:
        return render_internal(data)
    lines = ['Правовая справка · '+legal['jurisdiction'],legal.get('title'),legal.get('quote'),
             legal['message'],legal.get('source'),legal.get('checked')]
    answer='\n'.join(filter(None,lines))
    if data.get('corporate_question'):
        internal,step=render_internal(data)
        return internal+'\n\n'+answer,step
    return answer,'legal_context' if legal['status']=='clarify' else ''


def render_internal(data):
    a=data.get('model_answer') or {}
    if data.get('clarification'):
        c=data['clarification']
        return c['question']+' '+', '.join(o['label'] for o in c['options'])+'.','department'
    if a.get('status')=='clarify':
        return a['question'],'context'
    if a.get('status')=='approved':
        return (a['text']+'\n\nУтверждённое разъяснение службы качества к '+source_line(a,a['point'])+
                '\nСогласовал(а) '+a['reviewer']+', '+a['approved_at'][:10]),''
    if a.get('status')=='draft' and a.get('claims'):
        paragraphs=[]
        for claim in a['claims']:
            refs=claim.get('references',[])
            if not refs:
                break
            lines=[claim['text']]
            for ref in refs:
                i=ref['source']-1
                hits=data.get('results',[])
                if not 0<=i<len(hits):
                    break
                h=hits[i]
                if not any(c['quote']==ref['quote'] and c['number']==ref['point'] for c in h['citations']):
                    break
                lines.append(source_line(h,ref['point']))
                if ref['quote'] not in claim['text']:
                    lines.append('«'+ref['quote']+'»')
            else:
                paragraphs.append('\n'.join(lines))
                continue
            break
        else:
            return '\n\n'.join(paragraphs+[a.get('message','')]).strip(),''
    if a.get('status') in ('support','manager'):
        return a['message'],''
    if a.get('status')=='unavailable':
        return 'Сейчас локальная модель недоступна. Пожалуйста, повторите вопрос позже.',''
    return 'По доступным регламентам не удалось подтвердить ответ.', 'quality' if a.get('route')=='quality' else 'scope'


def respond(letter, previous, api=local_api):
    ticket=''
    external_note=''
    ticket_question=''
    question=letter.text
    context=''
    department='all'
    next_step=''
    answer=''
    if previous and previous['step']:
        question,context,department=previous['question'],previous['context'],previous['department']
        step=previous['step']
        if not letter.text or len(letter.text)>1000:
            answer='Пришлите уточнение отдельной строкой длиной до 1000 символов.'
            next_step=step
        elif step=='scope':
            if re.fullmatch(r'да[.! ]*',letter.text,re.I) or UNKNOWN.fullmatch(letter.text):
                next_step='quality'
            elif re.fullmatch(r'нет[.! ]*',letter.text,re.I):
                answer='По вопросам вне регламентов обратитесь к своему руководителю.'
            else:
                answer='Это вопрос по внутреннему регламенту? Ответьте «да» или «нет».'
                next_step='scope'
        elif UNKNOWN.fullmatch(letter.text):
            if step=='legal_context':
                answer='Подтвердить применимую норму не удалось. За правовым разъяснением обратитесь в юридическую службу.'
            else:
                next_step='quality'
        elif step=='department':
            depts=department_scopes(letter.text)
            if len(depts)==1:
                department=depts.pop()
            else:
                answer='Укажите одно подразделение: '+', '.join(LABELS.values())+'.'
                next_step=step
        elif len(context)+len(letter.text)+2<=1000:
            context='; '.join(filter(None,[context,letter.text]))
        else:
            answer='Контекст слишком длинный. Начните новое письмо и кратко опишите ситуацию.'
    if not answer and next_step!='quality':
        if not question or len(question)>2000:
            answer='Сформулируйте один вопрос о процессе длиной до 2000 символов. При затруднении обратитесь в службу поддержки.'
        else:
            req=dict(question=question,clarification=context,department=department,status='all',limit=5,generate_answer=True,generate_model=True)
            try:
                data=api('search',req)
            except HTTPError as exc:
                if exc.code!=400:
                    raise
                return dict(answer='Не удалось однозначно сопоставить вопрос и уточнение. Пришлите одним письмом вопрос, этап и подразделение.',
                            step='',question=question,context=context,department=department)
            department=data.get('filters',{}).get('department',department)
            answer,next_step=render(data)
            if data.get('corporate_question'):
                ticket_question=data['corporate_question']
                external_note=render({'legal':data['legal']})[0]
            if next_step=='scope':
                if department!='all' or re.search(r'\bрегламент\w*\b',question,re.I):
                    next_step='quality'
                else:
                    answer+=' Это вопрос по внутреннему регламенту? Ответьте «да» или «нет».'
    if next_step=='quality':
        rid=hashlib.sha256((letter.sender+'\n'+letter.mid).encode()).hexdigest()[:32]
        details='\n'.join(filter(None,['Подразделение: '+LABELS[department] if department in LABELS else '',
                                        'Уточнение пользователя: '+context if context else '']))
        try:
            status=api('quality-requests',dict(id=rid,question=ticket_question or question,context=details))['request']['status']
        except HTTPError:
            status='error'
        answer='По доступным регламентам не удалось подтвердить ответ. '+(
            f'Почтовый сервер принял обращение Q-{rid} в службу качества.' if status=='accepted' else
            f'Отправку обращения Q-{rid} подтвердить не удалось. Свяжитесь со службой качества.')
        if external_note:
            answer+='\n\n'+external_note
        if status in ('accepted','uncertain','sending'):
            ticket=rid
        next_step=''
    if next_step:
        answer+='\n\nОтветьте на это письмо, сохранив переписку.'
    return dict(answer=answer,step=next_step,question=question,context=context,department=department,ticket=ticket)


def setup_chat_notifications(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_notifications (
        ticket TEXT PRIMARY KEY, recipient TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting')""")


def allowed_employee(address):
    return address in {s.strip().casefold() for s in os.environ.get('EMPLOYEE_MAIL_ALLOW', '').split(',')}


def chat_recipient(payload):
    enabled = payload.get('notify_by_email', False)
    if not isinstance(enabled, bool):
        raise ValueError('Проверьте выбор отправки по почте.')
    if not enabled:
        return ''
    address = payload.get('notification_email')
    if not isinstance(address, str) or len(address) > 254 or not _MAIL.fullmatch(address):
        raise ValueError('Укажите один корректный адрес сотрудника.')
    return address.casefold()


def send_chat_approval(db, ticket, answer, configuration, allowed):
    """Reserve the delivery before SMTP. A second approval cannot send another copy."""
    setup_chat_notifications(db)
    row = db.execute("SELECT recipient FROM chat_notifications WHERE ticket=? AND state='waiting'", (ticket,)).fetchone()
    if not row or not answer or answer.get('status') != 'approved':
        return
    recipient = row['recipient']
    if not allowed(recipient):
        return 'unavailable'
    if db.execute("SELECT value FROM app_settings WHERE key='employee_mail_enabled'").fetchone()[0] != '1':
        return 'unavailable'
    try:
        smtp = configuration()
    except ValueError:
        return 'unavailable'
    msg = EmailMessage()
    msg['From'], msg['To'] = smtp.sender, recipient
    msg['Subject'] = 'Утверждённый ответ по обращению Q-' + ticket
    msg['Date'] = formatdate(localtime=True)
    msg['Message-ID'] = '<chat-quality.' + ticket + '@' + smtp.sender.split('@')[1] + '>'
    msg['Auto-Submitted'] = 'auto-replied'
    msg.set_content(render_internal({'model_answer': answer})[0])
    with db:
        claimed = db.execute("UPDATE chat_notifications SET state='sending' WHERE ticket=? AND state='waiting'", (ticket,))
    if not claimed.rowcount:
        return
    try:
        state = deliver(smtp, msg)
    except (OSError, ValueError):
        state = 'uncertain'
    with db:
        db.execute("UPDATE chat_notifications SET state=? WHERE ticket=?", (state, ticket))
    return state


def setup(db):
    db.row_factory=sqlite3.Row
    db.executescript('''CREATE TABLE IF NOT EXISTS cursor(mailbox TEXT PRIMARY KEY, validity TEXT, uid INTEGER);
        CREATE TABLE IF NOT EXISTS followups(ticket TEXT PRIMARY KEY, account TEXT NOT NULL, sender TEXT NOT NULL,
        mid TEXT NOT NULL, subject TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'waiting', checked REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS letters(account TEXT NOT NULL, sender TEXT NOT NULL,
        mid TEXT NOT NULL, parent TEXT NOT NULL, subject TEXT NOT NULL, text TEXT NOT NULL,
        reply_id TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'queued', result TEXT,
        PRIMARY KEY(account,sender,mid), UNIQUE(account,reply_id));''')


def collect(db, config, address, employees, open_imap=imaplib.IMAP4_SSL):
    box=json.dumps([address,config.host,config.port,config.username,config.mailbox])
    with open_imap(config.host,config.port,ssl_context=ssl.create_default_context(),timeout=20) as mail:
        mail.login(config.username,config.password)
        if mail.select(config.mailbox,readonly=True)[0]!='OK':
            raise OSError('Не удалось открыть папку.')
        _, values=mail.response('UIDVALIDITY')
        if not values or not isinstance(values[0],bytes) or not values[0].isdigit():
            raise OSError('Почтовый сервер не указал версию папки.')
        validity=values[0].decode('ascii')
        row=db.execute('SELECT * FROM cursor WHERE mailbox=?',(box,)).fetchone()
        last=row['uid'] if row and row['validity']==validity else 0
        ok,rows=mail.uid('search',None,'UID',f'{last+1}:*')
        if ok!='OK' or not rows or not isinstance(rows[0],bytes):
            raise OSError('Не удалось получить номера писем.')
        for uid in sorted(int(x) for x in rows[0].split() if x.isdigit() and int(x)>last)[:30]:
            ok,data=mail.uid('fetch',str(uid),f'(BODY.PEEK[]<0.{MAX_MESSAGE_BYTES+1}>)')
            if ok!='OK':
                raise OSError('Не удалось прочитать письмо.')
            blocks=[t[1] for t in data if isinstance(t,tuple) and len(t)==2 and isinstance(t[1],bytes)]
            # A UID may have been expunged after SEARCH.
            letter=parse_letter(blocks[0],address,employees) if len(blocks)==1 else None
            with db:
                if letter:
                    digest=hashlib.sha256((address+'\n'+letter.sender+'\n'+letter.mid).encode()).hexdigest()
                    db.execute('''INSERT OR IGNORE INTO letters(account,sender,mid,parent,subject,text,reply_id)
                            VALUES(?,?,?,?,?,?,?)''',(address,letter.sender,letter.mid,letter.parent,letter.subject,letter.text,
                            '<assistant.'+digest+'@'+address.split('@')[1]+'>'))
                db.execute('INSERT OR REPLACE INTO cursor VALUES(?,?,?)',(box,validity,uid))


def process_queue(db, smtp, employees, api=local_api, send=deliver):
    rows=db.execute("SELECT rowid,* FROM letters WHERE account=? AND state IN ('queued','ready') ORDER BY rowid LIMIT 30",(smtp.sender,)).fetchall()
    for row in rows:
        def state(value):
            with db:
                db.execute('UPDATE letters SET state=? WHERE rowid=?',(value,row['rowid']))
        if row['sender'] not in employees:
            state('skipped')
            continue
        result=row['result']
        if result is None:
            parent=db.execute('SELECT result FROM letters WHERE account=? AND sender=? AND reply_id=?',
                              (smtp.sender,row['sender'],row['parent'])).fetchone()
            letter=Letter(*(row[k] for k in ('sender','mid','parent','subject','text')))
            result=respond(letter,json.loads(parent[0]) if parent and parent[0] else None,api)
            with db:
                db.execute("UPDATE letters SET result=?,state='ready' WHERE rowid=?",(json.dumps(result,ensure_ascii=False),row['rowid']))
        else:
            result=json.loads(result)
        reply=EmailMessage()
        reply['From']=smtp.sender
        reply['To']=row['sender']
        reply['Subject']='Re: '+re.sub(r'^(?:re:\s*)+','',row['subject'],flags=re.I)
        reply['Date']=formatdate(localtime=True)
        reply['Message-ID']=row['reply_id']
        reply['In-Reply-To']=row['mid']
        reply['References']=' '.join(filter(None,[row['parent'],row['mid']]))
        reply['Auto-Submitted']='auto-replied'
        reply['X-Auto-Response-Suppress']='All'
        reply.set_content(result['answer'])
        # SMTP may accept before the local commit. Never repeat an ambiguous delivery.
        if result.get('ticket'):
            with db:
                db.execute('INSERT OR IGNORE INTO followups(ticket,account,sender,mid,subject) VALUES(?,?,?,?,?)',
                           (result['ticket'],smtp.sender,row['sender'],row['mid'],reply['Subject']))
        state('sending')
        outcome=send(smtp,reply)
        with db:
            db.execute('UPDATE letters SET state=? WHERE rowid=?',(outcome,row['rowid']))



def process_followups(db, smtp, employees, api=local_api, send=deliver):
    now=time.time()
    rows=db.execute("SELECT * FROM followups WHERE account=? AND state='waiting' AND checked<? ORDER BY checked,ticket LIMIT 20",
                    (smtp.sender,now-60)).fetchall()
    for row in rows:
        ticket=row['ticket']
        with db:
            db.execute('UPDATE followups SET checked=? WHERE ticket=?',(now,ticket))
        if row['sender'] not in employees:
            continue
        try:
            answer=api('quality-requests/'+ticket,None).get('approved_answer')
        except HTTPError as exc:
            if exc.code!=404:
                raise
            continue
        if not answer or answer.get('status')!='approved':
            continue
        body,_=render(dict(model_answer=answer))
        reply=EmailMessage()
        reply['From']=smtp.sender
        reply['To']=row['sender']
        reply['Subject']=row['subject']
        reply['Date']=formatdate(localtime=True)
        reply['In-Reply-To']=reply['References']=row['mid']
        reply['Message-ID']='<quality.'+ticket+'@'+smtp.sender.split('@')[1]+'>'
        reply['Auto-Submitted']='auto-replied'
        reply.set_content(body)
        with db:
            db.execute("UPDATE followups SET state='sending' WHERE ticket=?",(ticket,))
        outcome=send(smtp,reply)
        with db:
            db.execute('UPDATE followups SET state=? WHERE ticket=?',(outcome,ticket))


def main():
    import fcntl
    parser=argparse.ArgumentParser(description='Почтовый канал корпоративного ассистента')
    parser.add_argument('--once',action='store_true',help='Один цикл приёма и ответа')
    parser.add_argument('--status',action='store_true',help='Число писем по состоянию обработки')
    parser.add_argument('--database',type=Path,default=Path(__file__).resolve().parent/'data'/'employee-mail.sqlite3')
    args=parser.parse_args()
    os.umask(0o077)
    args.database.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(args.database)) as db:
        setup(db)
        if args.status:
            print(dict(db.execute('SELECT state,COUNT(*) FROM letters GROUP BY state')))
            return
        inbox=InboxConfig.from_environment('EMPLOYEE')
        smtp=MailConfig.from_environment('EMPLOYEE',recipient_required=False)
        employees={x.strip().casefold() for x in os.environ.get('EMPLOYEE_MAIL_ALLOW','').split(',') if x.strip()}
        if not employees or any(not _MAIL.fullmatch(a) for a in employees):
            raise SystemExit('Укажите разрешённые адреса сотрудников в EMPLOYEE_MAIL_ALLOW.')
        with args.database.with_suffix(args.database.suffix+'.lock').open('a') as lock:
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit('Для этой базы уже запущен обработчик.') from None
            with db:
                db.execute("UPDATE letters SET state='uncertain' WHERE state='sending'")
                db.execute("UPDATE followups SET state='uncertain' WHERE state='sending'")
            while True:
                failures=[]
                try:
                    enabled=local_api('settings/employee-mail').get('enabled') is True
                except (URLError,OSError):
                    print('Не удалось проверить настройку почтового канала.',flush=True)
                    if args.once:
                        raise SystemExit(1)
                    time.sleep(10)
                    continue
                if not enabled:
                    if args.once:
                        print('Почтовый канал сотрудников выключен.')
                        return
                    time.sleep(10)
                    continue
                try:
                    collect(db,inbox,smtp.sender,employees)
                except (OSError,imaplib.IMAP4.error):
                    failures.append('Не удалось проверить входящую почту.')
                try:
                    process_queue(db,smtp,employees)
                    process_followups(db,smtp,employees)
                except (URLError,OSError):
                    failures.append('Локальный чат недоступен. Вопрос сохранён в очереди.')
                if failures:
                    print(' '.join(failures),flush=True)
                if args.once:
                    if failures:
                        raise SystemExit(1)
                    return
                time.sleep(10)


if __name__=='__main__':
    main()
