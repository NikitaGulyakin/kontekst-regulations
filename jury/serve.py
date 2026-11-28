"""Serve the employee application and isolated jury mailboxes on loopback."""
import argparse
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
from contextvars import ContextVar
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler

import jury_mailbox as mailstore
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app
import employee_mail
import quality_supplements
from quality_mail import MailConfig, deliver
from quality_inbox import InboxConfig
from retrieval import numbered_citations

session = ContextVar('jury_session')
base_connect = app.connect
BOT, QUALITY, EMPLOYEE = 'bot@jury.invalid', 'quality@jury.invalid', 'employee@jury.invalid'
RID = r'[0-9a-f]{32}'
search_slots = threading.BoundedSemaphore(2)
locks = [threading.RLock() for _ in range(31)]
login_lock = threading.Lock()
progress_lock = threading.Lock()
progress = {}


def sign(purpose, value):
    return hmac.new(secret, (purpose+':'+value).encode(), hashlib.sha256).hexdigest()


def database():
    return base_connect(state/(session.get()+'.db'))


class SessionSMTP:
    @staticmethod
    def from_environment():
        sid = session.get()
        return MailConfig('127.0.0.1', servers['SMTP'].server_address[1], 'ssl', sid, sign('mail',sid), BOT, QUALITY)


class SessionIMAP:
    @staticmethod
    def from_environment():
        sid = session.get()
        return InboxConfig('127.0.0.1', servers['IMAP'].server_address[1], sid, sign('mail',sid), 'INBOX')


def initialize(sid):
    with login_lock:
        path = state/(sid+'.db')
        if len(list(state.glob('*.db'))) >= 250:
            raise ValueError('Лимит испытательных сессий исчерпан.')
        with sqlite3.connect(f'file:{template}?mode=ro', uri=True) as src, sqlite3.connect(path) as dst:
            src.backup(dst)


def read_mail(dest, mid):
    with sqlite3.connect(servers['SMTP'].path) as db:
        row = db.execute('SELECT raw FROM messages WHERE account=? AND dest=? AND mid=? ORDER BY id DESC LIMIT 1',
                         (session.get(),dest,mid)).fetchone()
    return BytesParser(policy=policy.default).parsebytes(row[0]) if row else None


def respond_mail(sender, dest, subject, body, mid, parent=''):
    msg = EmailMessage()
    msg['From'],msg['To'],msg['Subject'],msg['Message-ID'] = sender,dest,subject,mid
    if parent:
        msg['In-Reply-To'] = parent
    msg.set_content(body)
    if deliver(SessionSMTP.from_environment(),msg) != 'accepted':
        raise ValueError('Стендовый почтовый сервер не подтвердил приём.')


def clean(payload):
    if isinstance(payload, list):
        for item in payload:
            clean(item)
    elif isinstance(payload, dict):
        if 'original_available' in payload:
            payload['original_available'] = False
        if 'source_url' in payload:
            payload['source_url'] = ''
        for item in payload.values():
            clean(item)
    return payload


class Handler(app.Handler):
    # This SMTP server stores messages inside the current jury session and has no relay.
    @staticmethod
    def allowed_employee(address):
        return address not in (BOT, QUALITY)

    def end_headers(self):
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('X-Robots-Tag','noindex, nofollow, noarchive')
        super().end_headers()

    def json_response(self, status, payload):
        super().json_response(status, clean(payload))

    def page(self, body, mime='text/html', cookie=None):
        data = body.encode()
        self.send_response(200)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if cookie:
            self.send_header('Set-Cookie',cookie)
        self.end_headers()
        self.wfile.write(data)

    def sid(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie',''))
            value = cookie['jury_session'].value
        except (KeyError,ValueError):
            return None
        sid, _, mac = value.partition('.')
        if re.fullmatch(RID,sid) and re.fullmatch(r'[0-9a-f]{64}',mac) and hmac.compare_digest(sign('cookie',sid),mac) and (state/(sid+'.db')).is_file():
            return sid

    def allowed_request(self):
        host = self.headers.get('Host','')
        origin = self.headers.get('Origin')
        return host in (external,local) and (not origin or origin in ('https://'+external,'http://'+local))

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)

    def do_DELETE(self):
        self.error_json(405,'Управление оригиналами доступно владельцу базы.')

    do_PATCH = do_DELETE

    def dispatch(self, post):
        if not self.allowed_request():
            return self.error_json(403,'Недопустимый адрес запроса.')
        path = urlsplit(self.path).path
        sid = self.sid()
        if path == '/access' and post:
            if not hmac.compare_digest(self.headers.get('Authorization','').encode(), b'Bearer '+secret):
                return self.error_json(401,'Проверьте код доступа.')
            if not sid:
                sid = secrets.token_hex(16)
                try:
                    initialize(sid)
                except ValueError as exc:
                    return self.error_json(429,str(exc))
            return self.page('{"ok":true}','application/json','jury_session='+sid+'.'+sign('cookie',sid)+'; Path=/; HttpOnly; SameSite=Strict; Secure')
        if not post and path in ('/jury/login.js','/jury/jury.css'):
            return self.asset(path)
        if not sid:
            if not post and path=='/':
                return self.page((assets/'login.html').read_text())
            return self.error_json(401,'Нужен код жюри.')
        token = session.set(sid)
        try:
            if not post and path=='/':
                page = (app.STATIC/'index.html').read_text().replace('<html lang="ru">','<html lang="ru" data-jury="true">')
                page = page.replace('</head>','<link rel="stylesheet" href="/jury/jury.css"><script src="/jury/tools.js" defer></script></head>')
                page = page.replace('<div class="suggestions"', (assets/'panels.html').read_text()+'<div class="suggestions"')
                return self.page(page.replace('Добавьте документы, по которым нужно искать ответы.','Для поиска доступны четыре проверенных регламента.'))
            if not post and path=='/jury/example.json':
                return self.json_response(200,example)
            if not post and re.fullmatch('/jury/progress/'+RID,path):
                with progress_lock:
                    message = progress.get((sid,path.rsplit('/',1)[1]),'')
                return self.json_response(200,{'message':message})
            if not post and path=='/jury/tools.js':
                return self.asset(path)
            if not post and re.fullmatch('/jury/source/'+RID,path):
                return self.source(path.rsplit('/',1)[1])
            if not post and (path in ('/static/app.js','/static/style.css','/api/documents','/api/model-usage','/api/settings/employee-mail','/api/integration-status') or re.fullmatch('/api/quality-requests/'+RID,path)):
                return super().do_GET()
            if post and path=='/api/search':
                if not search_slots.acquire(timeout=8):
                    return self.error_json(429,'Модель занята. Повторите вопрос через несколько секунд.')
                try:
                    return super().do_POST()
                finally:
                    with progress_lock:
                        progress.pop((sid,self.headers.get('X-Search-Id')),None)
                    search_slots.release()
            if post and (path in ('/api/quality-requests','/api/settings/incoming-mail','/api/settings/employee-mail') or re.fullmatch('/api/quality-requests/'+RID+'/sync',path)):
                return super().do_POST()
            if post and (re.fullmatch('/jury/ticket/'+RID+'/(reply|approve)',path) or path=='/jury/letter'):
                if self.headers.get_content_type()!='application/json':
                    return self.error_json(415,'Требуется JSON.')
                body=json.loads(self.read_body(24000))
                if not isinstance(body,dict):
                    raise ValueError('Проверьте формат.')
                with locks[int(sid[:4],16)%len(locks)]:
                    if path=='/jury/letter':
                        return self.letter(body)
                    _, _, _, rid, action = path.split('/')
                    return self.ticket(rid,action,body)
            return self.error_json(404,'Страница не найдена.')
        except (ValueError,UnicodeError) as exc:
            return self.error_json(400,str(exc))
        except (sqlite3.Error,OSError):
            return self.error_json(503,'Не удалось завершить операцию. Проверьте состояние обращения.')
        finally:
            session.reset(token)

    def search_status(self, kind, data):
        request_id=self.headers.get('X-Search-Id','')
        if kind=='status' and re.fullmatch(RID,request_id):
            with progress_lock:
                progress[session.get(),request_id]=data['message']

    def asset(self,path):
        return self.page((assets/path.rsplit('/',1)[1]).read_text(),'text/javascript' if path.endswith('.js') else 'text/css')

    def source(self, aid):
        with database() as db:
            row = db.execute('SELECT s.request_id,d.text FROM quality_supplements s JOIN documents d ON d.id=s.document_id WHERE s.id=? AND s.active=1',(aid,)).fetchone()
            ans = quality_supplements.for_request(db,row['request_id']) if row else None
            if not ans or ans['approval_id']!=aid:
                return self.error_json(404,'Источник недоступен.')
            quotes = [c['quote'] for line in row['text'].splitlines() for c in numbered_citations(line) if c['number']==ans['point']]
        return self.page('<!doctype html><html lang="ru"><meta charset="utf-8"><title>Источник пояснения</title><link rel="stylesheet" href="/jury/jury.css"><main class="jury-login"><h1>'+html.escape(ans['title'])+'</h1><h2>Пункт '+html.escape(ans['point'])+'</h2>'+''.join('<p>'+html.escape(q)+'</p>' for q in quotes)+'</main></html>')

    def ticket(self,rid,action,body):
        with database() as db:
            req = db.execute('SELECT * FROM quality_requests WHERE id=?',(rid,)).fetchone()
            if not req or req['status']!='accepted':
                return self.error_json(404,'Отправленное обращение не найдено.')
            parent = '<q-'+rid+'@quality-assistant.invalid>'
            original = read_mail(QUALITY,parent)
            if not original:
                return self.error_json(409,'Письмо ещё не поступило в ящик службы качества.')
            mid = '<clarification.'+rid+'@jury.invalid>'
            if action=='reply':
                text = body.get('text')
                if not isinstance(text,str) or not 1<=len(text.strip())<=4000:
                    raise ValueError('Введите пояснение длиной от 1 до 4000 символов.')
                prev = read_mail(BOT,mid)
                if prev and prev.get_content().strip()!=text.strip():
                    return self.error_json(409,'Письмо уже отправлено. Откройте его по номеру обращения.')
                if not prev:
                    respond_mail(QUALITY,BOT,'Re: '+str(original['Subject']),text.strip(),mid,parent)
                return self.json_response(200,{'sent':True})
            letter = read_mail(BOT,mid)
            if not letter:
                return self.error_json(409,'Сначала отправьте письмо службы качества.')
            text = letter.get_content().strip()
            if not db.execute('SELECT 1 FROM quality_replies WHERE request_id=? AND body=?',(rid,text)).fetchone():
                return self.error_json(409,'Сначала получите письмо кнопкой проверки почты.')
            doc,point = body.get('document',''),body.get('point','')
            if not isinstance(doc,str) or not re.fullmatch(RID,doc) or not isinstance(point,str) or not re.fullmatch(r'\d+(?:\.\d+)+',point):
                raise ValueError('Выберите документ и введите номер пункта.')
            quality_supplements.publish(db,rid,doc,point,text,'Сотрудник службы качества · сессия жюри')
            db.commit()
            ans = quality_supplements.for_request(db,rid)
            if not ans:
                raise ValueError('Регламент утратил актуальность.')
        with database() as db:
            delivery = employee_mail.send_chat_approval(db, rid, ans, SessionSMTP.from_environment, self.allowed_employee)
        self.followups(rid)
        return self.json_response(200,{'approved_answer':ans, 'chat_mail':delivery})

    def internal_api(self,path,body):
        req = Request('http://'+local+'/api/'+path,None if body is None else json.dumps(body).encode(),
                      headers={'Content-Type':'application/json','Cookie':self.headers['Cookie']})
        with build_opener(ProxyHandler({})).open(req,timeout=95) as response:
            return json.load(response)

    def followups(self,rid):
        with database() as db:
            if db.execute("SELECT value FROM app_settings WHERE key='employee_mail_enabled'").fetchone()[0]!='1':
                return
            db.execute("UPDATE followups SET checked=0 WHERE ticket=? AND state='waiting'",(rid,))
            db.commit()
            employee_mail.process_followups(db,SessionSMTP.from_environment(),{EMPLOYEE},self.internal_api)

    def letter(self,body):
        with database() as db:
            if db.execute("SELECT value FROM app_settings WHERE key='employee_mail_enabled'").fetchone()[0]!='1':
                return self.error_json(403,'Ответы сотрудникам по почте выключены в настройках.')
            text=body.get('text','')
            if not isinstance(text,str) or len(text)>2000:
                raise ValueError('Максимальная длина письма — 2000 символов.')
            if text.strip():
                parent=body.get('parent','')
                if parent and (not isinstance(parent,str) or len(parent)>160 or not read_mail(EMPLOYEE,parent)):
                    raise ValueError('Исходное письмо не найдено.')
                respond_mail(EMPLOYEE,BOT,'Вопрос сотрудника',text.strip(),'<'+secrets.token_hex(16)+'@jury.invalid>',parent)
            employee_mail.collect(db,SessionIMAP.from_environment(),BOT,{EMPLOYEE})
            employee_mail.process_queue(db,SessionSMTP.from_environment(),{EMPLOYEE},self.internal_api)
            employee_mail.process_followups(db,SessionSMTP.from_environment(),{EMPLOYEE},self.internal_api)
        with sqlite3.connect(servers['SMTP'].path) as inbox:
            rows=inbox.execute("SELECT raw FROM messages WHERE account=? AND (dest=? OR mid LIKE '<chat-quality.%') ORDER BY id DESC LIMIT 15",
                               (session.get(),EMPLOYEE)).fetchall()
        messages = [BytesParser(policy=policy.default).parsebytes(row[0]) for row in rows]
        return self.json_response(200,{'letters':[{'text':m.get_content().strip(),'id':str(m['Message-ID']), 'to':str(m['To'])} for m in messages]})


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for name in ('state','seed','key','origin'):
        parser.add_argument('--'+name,required=True)
    parser.add_argument('--example',type=Path)
    parser.add_argument('--port',type=int,default=18874)
    args=parser.parse_args()
    os.umask(0o077)
    assets=Path(__file__).resolve().parent
    state=Path(args.state).resolve()
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    example=json.loads(args.example.read_text()) if args.example else {}
    external=urlsplit(args.origin).netloc
    local='127.0.0.1:'+str(args.port)
    secret=Path(args.key).read_bytes().strip()
    if len(secret)<24 or not external or urlsplit(args.origin).scheme!='https':
        raise SystemExit('Требуются защищённый адрес и действующий код жюри.')
    template=state/'seed.sqlite3'
    app.DB_PATH=template
    allowed=app.permitted_hashes()
    if not allowed or len(allowed)!=4:
        raise SystemExit('Нужен манифест четырёх регламентов.')
    app.init_db()
    with base_connect() as db:
        with sqlite3.connect(Path(args.seed).resolve().as_uri()+'?mode=ro',uri=True) as src:
            src.row_factory=sqlite3.Row
            docs=src.execute('SELECT * FROM documents').fetchall()
        if len(docs)!=4 or {hashlib.sha256(r['original']).hexdigest() for r in docs}!=allowed or {r['content_sha256'] for r in docs}!=allowed:
            raise SystemExit('Проверьте состав базы.')
        columns=['id','name','text','created_at',*app.META_COLUMNS]
        db.execute('DELETE FROM documents')
        db.executemany('INSERT INTO documents ('+','.join(columns)+') VALUES ('+','.join('?' for _ in columns)+')',
                       [[row[col] for col in columns] for row in docs])
        db.execute("UPDATE documents SET source_url=''")
        db.execute("UPDATE app_settings SET value='1' WHERE key IN ('incoming_mail_enabled','employee_mail_enabled')")
        employee_mail.setup(db)
    servers=mailstore.start(state,lambda sid:sign('mail',sid))
    app.connect=database
    app.MailConfig,app.InboxConfig=SessionSMTP,SessionIMAP
    os.environ['EMPLOYEE_MAIL_FROM']=BOT
    print('Готов пользовательский стенд',args.port,flush=True)
    app.ThreadingHTTPServer(('127.0.0.1',args.port),Handler).serve_forever()
