"""Approved answers attached to a numbered provision of an identified document version."""
from datetime import date, datetime, timezone
import hashlib
from uuid import uuid4

from corpus_policy import permitted_hashes
from document_processing import extract_document
from retrieval import department_scopes, numbered_citations


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS quality_supplements (
        id TEXT PRIMARY KEY, document_id TEXT NOT NULL, digest TEXT NOT NULL,
        point TEXT NOT NULL, department TEXT NOT NULL, question_key TEXT NOT NULL, context_key TEXT NOT NULL,
        body TEXT NOT NULL, reviewer TEXT NOT NULL, approved_at TEXT NOT NULL,
        request_id TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1)''')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS one_active_supplement ON quality_supplements(question_key,department,context_key) WHERE active=1')


def key(question):
    return ' '.join(question.casefold().replace('ё','е').strip(' ?!.').split())


def publish(db, request_id, document, point, body, reviewer):
    if not body.strip() or len(body) > 4000 or not reviewer.strip():
        raise ValueError('Нужны утверждённый текст и имя согласовавшего сотрудника.')
    allowed = permitted_hashes()
    db.execute('BEGIN IMMEDIATE')
    doc = db.execute('SELECT * FROM documents WHERE id=?', (document,)).fetchone()
    req = db.execute('SELECT question,context FROM quality_requests WHERE id=?', (request_id,)).fetchone()
    if not req or not doc or not doc['original'] or hashlib.sha256(doc['original']).hexdigest()!=doc['content_sha256'] or (allowed is not None and doc['content_sha256'] not in allowed):
        raise ValueError('Проверьте обращение и версию исходного документа.')
    scopes = department_scopes(doc['title']+' '+doc['name'])
    original_text = extract_document(doc['name'],doc['original'])['text']
    if len(scopes)!=1 or not any(c['number']==point for line in original_text.splitlines() for c in numbered_citations(line)):
        raise ValueError('Не удалось однозначно определить подразделение и найти указанный пункт.')
    dept = scopes.pop()
    named = department_scopes(req['question'])
    if named and named!={dept}:
        raise ValueError('Подразделение обращения отличается от подразделения документа.')
    raw_context = req['context'].strip()
    if raw_context.startswith('Подразделение: '):
        first, _, raw_context = raw_context.partition('\n')
        if department_scopes(first)!={dept}:
            raise ValueError('Подразделение в уточнении отличается от подразделения документа.')
    context_key = key(raw_context.removeprefix('Уточнение пользователя: '))
    question_key = key(req['question'])
    existing = db.execute('SELECT * FROM quality_supplements WHERE question_key=? AND department=? AND context_key=? AND active=1',(question_key,dept,context_key)).fetchone()
    if existing:
        if all(existing[k]==v for k,v in [('body',body.strip()),('digest',doc['content_sha256']),('document_id',document),('point',point),('request_id',request_id)]):
            return existing['id']
        db.execute('UPDATE quality_supplements SET active=0 WHERE id=?',(existing['id'],))
    uid = uuid4().hex
    db.execute('INSERT INTO quality_supplements VALUES(?,?,?,?,?,?,?,?,?,?,?,1)',
               (uid,document,doc['content_sha256'],point,dept,question_key,context_key,body.strip(),reviewer.strip(),datetime.now(timezone.utc).isoformat(),request_id))
    return uid


def find(db, question, department, status, clarification=''):
    # Corrections apply only to the exact approved question, including explicitly recorded context.
    rows = db.execute('''SELECT s.*, d.name,d.title,d.source_url,d.status,d.original,d.effective_from,d.effective_until,
                          r.context FROM quality_supplements s JOIN documents d ON d.id=s.document_id
                          JOIN quality_requests r ON r.id=s.request_id
                          WHERE s.active=1 AND s.digest=d.content_sha256 AND s.question_key=?''',(key(question),)).fetchall()
    if not rows:
        return None
    allowed = permitted_hashes()
    today = date.today().isoformat()
    rows = [r for r in rows if (allowed is None or r['digest'] in allowed) and r['original'] and hashlib.sha256(r['original']).hexdigest()==r['digest']
            and r['status']!='outdated'
            and (not r['effective_from'] or r['effective_from']<=today)
            and (not r['effective_until'] or r['effective_until']>=today)
            and (status!='current' or r['status']=='current')
            and (department=='all' or r['department']==department)
            and r['context_key']==key(clarification)]
    if not rows:
        return None
    if department=='all':
        prompt = {'question':'К какому подразделению относится ваш вопрос?',
                  'options':[{'id':i,'label':s} for i,s in [('dbrct','ДБРЦТ'),('technical','Техническая дирекция'),('security','Дирекция ИБ')]]}
        # Reuse an approval for an unknown department only if the reviewed ticket
        # itself had no selected department and there are no competing approvals.
        if len(rows) == 1 and not rows[0]['context'].strip().startswith('Подразделение:'):
            prompt['approved_for_unknown'] = approved_answer(rows[0])
        return {'clarification':prompt}
    return {'model_answer':approved_answer(rows[0])}


def approved_answer(row):
    return dict(status='approved',approval_id=row['id'],method='rule',text=row['body'],point=row['point'],title=row['title'] or row['name'],
                reviewer=row['reviewer'],approved_at=row['approved_at'],source_url=row['source_url'],document_id=row['document_id'])

def for_request(db, request_id):
    row = db.execute("""SELECT r.question,s.context_key,s.department,s.id FROM quality_supplements s
                      JOIN quality_requests r ON s.request_id=r.id WHERE r.id=? AND s.active=1""",(request_id,)).fetchone()
    if not row:
        return None
    data = find(db,row['question'],row['department'],'all',row['context_key']) or {}
    answer = data.get('model_answer',{})
    return answer if answer.get('approval_id')==row['id'] else None
