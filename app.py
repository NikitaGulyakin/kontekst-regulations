#!/usr/bin/env python3
"""Single-user local prototype for searching corporate documents."""
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
from datetime import date, datetime, timezone
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import uuid4

from retrieval import requested_contact_field, process_subjects, EMAIL_ADDRESS, asks_calendar_intake, requests_email_address, department_scopes, joint_departments, SearchIndex, contract_subqueries, customer_query_fallback, requested_literal, requested_point, scoped_quotation, missing_condition, strip_polite_intro
from document_processing import extract_document
from answer_validation import source_status_warnings
from quality_mail import MailConfig, MailConfigurationError, send_question
from quality_inbox import InboxConfig, InboxConfigurationError, InboxError, fetch_candidates
from corpus_policy import CorpusConfigurationError, permitted_hashes
import legal_search
import quality_supplements
import employee_mail
import local_model
from responsibility import scoped_role_wording
from glossary import find_terms, rewrite_query

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / 'static'
# The explicit synthetic-data mode gets its own database by default.
DB_PATH = ROOT / 'data' / ('development.sqlite3' if os.environ.get('ASSISTANT_CORPUS_MODE') == 'development' else 'documents.sqlite3')
MAX_UPLOAD = 10 * 1024 * 1024
MAX_BODY = MAX_UPLOAD + 128 * 1024
HOST = '127.0.0.1'
PORT = int(os.environ.get('ASSISTANT_PORT', '8765'))
INDEX_LOCK = threading.RLock()
INDEX_CACHE = {}
SOURCE_CACHE = {}
META_COLUMNS = {'title': "TEXT NOT NULL DEFAULT ''", 'version': "TEXT NOT NULL DEFAULT ''", 'status': "TEXT NOT NULL DEFAULT 'unknown'", 'effective_from': "TEXT NOT NULL DEFAULT ''", 'effective_until': "TEXT NOT NULL DEFAULT ''", 'owner': "TEXT NOT NULL DEFAULT ''", 'source_url': "TEXT NOT NULL DEFAULT ''", 'original': 'BLOB', 'sections_json': "TEXT NOT NULL DEFAULT ''", 'content_sha256': 'TEXT'}


def connect(path=None):
    path = path or DB_PATH
    # Restrict newly created local data; never change permissions on existing files.
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA secure_delete = ON')
    return db


def init_db():
    with connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)')
        present = {row['name'] for row in db.execute('PRAGMA table_info(documents)')}
        for column, spec in META_COLUMNS.items():
            if column not in present:
                db.execute(f'ALTER TABLE documents ADD COLUMN {column} {spec}')
        db.execute('CREATE INDEX IF NOT EXISTS documents_content_sha256 ON documents(content_sha256)')
        db.execute('CREATE INDEX IF NOT EXISTS documents_name ON documents(name)')
        # Old originals are retained. Compute missing hashes without deleting or
        # merging pre-existing duplicates. Originals unavailable in older bases
        # cannot be compared byte-for-byte and remain without a digest.
        cursor = db.execute("SELECT id, original FROM documents WHERE (content_sha256 IS NULL OR content_sha256 = '') AND original IS NOT NULL")
        for row in cursor:
            digest = hashlib.sha256(row['original']).hexdigest()
            db.execute('UPDATE documents SET content_sha256=? WHERE id=?', (digest, row['id']))
        db.execute('CREATE TABLE IF NOT EXISTS quality_requests (id TEXT PRIMARY KEY, question TEXT NOT NULL, context TEXT NOT NULL, created_at TEXT NOT NULL, status TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS quality_replies (request_id TEXT NOT NULL, digest TEXT NOT NULL, body TEXT NOT NULL, received_at TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY (request_id, digest))')
        quality_supplements.setup(db)
        employee_mail.setup_chat_notifications(db)
        db.execute('CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        db.execute("INSERT OR IGNORE INTO app_settings (key, value) VALUES ('incoming_mail_enabled', '0'), ('employee_mail_enabled', '0')")
        db.execute('''CREATE TABLE IF NOT EXISTS model_usage_daily (
            day TEXT NOT NULL, model TEXT NOT NULL, requests INTEGER NOT NULL DEFAULT 0,
            calls INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0, unknown_calls INTEGER NOT NULL DEFAULT 0,
            incomplete_requests INTEGER NOT NULL DEFAULT 0, elapsed_ms INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (day, model))''')
        # SQL triggers update a persistent revision even when another process
        # changes the data without going through this HTTP service.
        db.execute('CREATE TABLE IF NOT EXISTS documents_revision (id INTEGER PRIMARY KEY CHECK (id = 1), revision INTEGER NOT NULL)')
        db.execute('INSERT OR IGNORE INTO documents_revision (id, revision) VALUES (1, 0)')
        for action in ('INSERT', 'UPDATE', 'DELETE'):
            db.execute(f'''CREATE TRIGGER IF NOT EXISTS documents_revision_{action.lower()}
                AFTER {action} ON documents BEGIN
                  UPDATE documents_revision SET revision = revision + 1 WHERE id = 1;
                END''')


def clear_search_cache():
    # Drop cached text whenever a document or its metadata changes.
    with INDEX_LOCK:
        INDEX_CACHE.clear()
        SOURCE_CACHE.clear()


def record_model_usage(payload, generate_model):
    """Opt-in daily aggregates only; never store questions or source text."""
    if os.environ.get('ASSISTANT_USAGE_METRICS', '0') != '1':
        return
    usage = (payload.get('model_answer') or {}).get('usage')
    if usage is None:
        name = os.environ.get('ASSISTANT_LOCAL_MODEL_NAME', local_model.MODEL) if generate_model else 'none'
        name = name if name in local_model.LOCAL_MODELS else 'none'
        unknown = int(bool(generate_model and payload.get('results') and not payload.get('clarification')
                           and payload.get('model_answer') is not None
                           and payload['model_answer'].get('method') != 'rule'))
        usage = {'model':name, 'calls':0, 'input_tokens':0, 'output_tokens':0,
                 'unknown_calls':unknown, 'complete':not unknown, 'elapsed_ms':0}
    fields = ('calls', 'input_tokens', 'output_tokens', 'unknown_calls', 'elapsed_ms')
    if (usage.get('model') not in {*local_model.LOCAL_MODELS, 'none'} or
            any(type(usage.get(key)) is not int or not 0 <= usage[key] <= 10**12 for key in fields)):
        raise ValueError('Некорректные агрегированные показатели.')
    values = [usage[key] for key in fields]
    with connect() as db:
        db.execute('''INSERT INTO model_usage_daily
          (day,model,requests,calls,input_tokens,output_tokens,unknown_calls,incomplete_requests,elapsed_ms)
          VALUES (?,?,1,?,?,?,?,?,?)
          ON CONFLICT(day,model) DO UPDATE SET requests=requests+1, calls=calls+excluded.calls,
          input_tokens=input_tokens+excluded.input_tokens, output_tokens=output_tokens+excluded.output_tokens,
          unknown_calls=unknown_calls+excluded.unknown_calls,
          incomplete_requests=incomplete_requests+excluded.incomplete_requests, elapsed_ms=elapsed_ms+excluded.elapsed_ms''',
          (date.today().isoformat(), usage['model'], values[0], values[1], values[2], values[3],
           int(usage.get('complete') is not True or values[3] != 0), values[4]))


def safely_record_model_usage(payload, generate_model):
    try:
        record_model_usage(payload, generate_model)
    except (OSError, sqlite3.Error, ValueError):
        payload['usage_storage'] = 'unavailable'


DEPARTMENT_LABELS = {'dbrct': 'ДБРЦТ', 'security': 'Дирекция ИБ', 'technical': 'Техническая дирекция'}


def missing_question_subject(text):
    """Recognize empty placeholders and contextless speech while retaining short domain terms."""
    words = re.findall(r'[^\W_]+', text.casefold(), re.UNICODE)
    if not words:
        return True
    if re.fullmatch(r'\s*[\[<{].*[\]}>]\s*', text) and re.search(
            r'встав\w*|введ\w*|напиш\w*|укаж\w*|placeholder', text, re.I):
        return True
    if all(len(word) >= 4 and len(set(word)) == 1 for word in words):
        return True
    context_words = {'а','и','ну','да','нет','как','что','кто','где','когда','там','тут','же',
                     'то','у','с','в','на','об','о','это','этим','этого','этом','ему','им','их',
                     'них','оно','они','он','она','так','вот','быть','делать','почему','пожалуйста'}
    return all(word in context_words for word in words)


def detect_department(text):
    found = department_scopes(text)
    return next(iter(found)) if len(found) == 1 else None


_PRESALE_SCOPE = re.compile(
    r'(?<![-\w])пресейл(?:а|е|у|ом)?(?![-\w])|\bпресейлов\w*\s+(?:деятельност|регламент|процесс)',
    re.I)
_RFI = re.compile(r'\b(?:rfi|request\s+for\s+information)\b', re.I)
_BUDGET_BAN = 'бюджетная оценка не может использоваться для подачи в конкурс'


def budget_rfi_question(question):
    return (_RFI.search(question) and re.search(r'бюджетн\w*\s+оценк', question, re.I)
            and re.search(r'исключени|подач\w*\s+в\s+конкурс', question, re.I))


def security_presale_scope(question, department):
    return department == 'security' and bool(_PRESALE_SCOPE.search(question))


def presale_exception_candidates(index, document_ids, question):
    if not re.search(r'исключени|в как(?:их|ом) случа|без согласован', question, re.I):
        return []
    terms = [entry['term'] for entry in find_terms(question)]
    if len(terms) < 2:
        return []
    hits = index.point_hits(None, document_ids, max(terms, key=len))
    return [dict(hit, candidate_only=True) for hit in hits
            if re.search(r'\b(?:кроме|за исключением)\b', hit['literal_excerpt'], re.I)
            and all(re.search(r'\b' + re.escape(term) + r'\b', hit['literal_excerpt'], re.I)
                    for term in terms)]


def diversify_departments(results, limit):
    """Keep a close-scoring representative of each department in the results.

    This is a conservative signal to ask for clarification, not proof that
    every passage is applicable. Low-scoring alternatives remain out of view.
    """
    if not results or limit <= 0:
        return []
    best = max(item['score'] for item in results)
    threshold = best * 0.75
    representatives = {}
    for i, item in enumerate(results):
        department = item.get('department')
        if department and item['score'] >= threshold:
            representatives.setdefault(department, i)
    if len(representatives) < 2:
        return results[:limit]
    selected = set(list(representatives.values())[:limit])
    for index in range(len(results)):
        if len(selected) >= limit:
            break
        selected.add(index)
    return [results[i] for i in sorted(selected)]


def run_search(question, status_filter, department='all', limit=5, include_coverage=False, model_candidates=False,
               allow_unscoped_assignment=True):
    # The date is part of the key because documents can become effective at midnight.
    today = date.today().isoformat()
    allowed = permitted_hashes()
    presale = security_presale_scope(question, department) and not requested_literal(question)
    with INDEX_LOCK:
        with connect() as db:
            # A read transaction makes the revision and the documents part of
            # the same SQLite snapshot, including across concurrent writers.
            db.execute('BEGIN')
            revision = db.execute('SELECT revision FROM documents_revision WHERE id = 1').fetchone()['revision']
            allowed_key = tuple(sorted(allowed)) if allowed is not None else None
            source_key = (str(DB_PATH), allowed_key, revision)
            cache_key = (str(DB_PATH), status_filter, (department, presale), allowed_key, today, revision)
            for old_key in list(INDEX_CACHE):
                if (old_key[0], old_key[3], old_key[-2], old_key[-1]) != (str(DB_PATH), allowed_key, today, revision):
                    del INDEX_CACHE[old_key]
            snapshot = INDEX_CACHE.get(cache_key)
            if snapshot is None:
                rows = SOURCE_CACHE.get(source_key)
                if rows is None:
                    SOURCE_CACHE.clear()
                    original = ', original' if allowed is not None else ''
                    rows = db.execute('SELECT id, name, text, title, version, status, effective_from, effective_until, owner, source_url, original IS NOT NULL AS original_available, content_sha256, sections_json' + original + ' FROM documents').fetchall()
                    if allowed is not None:
                        approved = [row for row in rows if row['content_sha256'] in allowed]
                        if len(approved) != 4 or {row['content_sha256'] for row in approved} != allowed:
                            raise CorpusConfigurationError('Загрузите все четыре разрешённых регламента без повторов.')
                        verified = []
                        for row in approved:
                            if row['original'] is None or hashlib.sha256(row['original']).hexdigest() != row['content_sha256']:
                                raise CorpusConfigurationError('Оригинал регламента не соответствует утверждённой версии.')
                            document = dict(row)
                            extracted = extract_document(document['name'], document.pop('original'))
                            document['text'] = extracted['text'].strip()
                            document['sections_json'] = json.dumps(extracted['sections'], ensure_ascii=False) if Path(document['name']).suffix.lower() == '.pdf' else ''
                            verified.append(document)
                        rows = verified
                    else:
                        rows = [dict(row) for row in rows]
                    # Only retain one validated source snapshot; revision and
                    # manifest changes cannot reuse an earlier snapshot.
                    SOURCE_CACHE[source_key] = rows
                docs = [dict(row) for row in rows if status_filter == 'all' or (
                    row['status'] == 'current'
                    and (not row['effective_from'] or row['effective_from'] <= today)
                    and (not row['effective_until'] or row['effective_until'] >= today)
                )]
                if department != 'all':
                    docs = [row for row in docs if detect_department(row['title'] + ' ' + row['name']) == department]
                if presale:
                    docs = [row for row in docs if 'пресейл' in row['title'].casefold()]
        if snapshot is None:
            searchable = []
            metadata = {}
            keys = ('id', 'title', 'version', 'status', 'effective_from', 'effective_until', 'owner', 'source_url', 'original_available')
            for document in docs:
                sections = json.loads(document['sections_json']) if document['sections_json'] else [{'text': document['text'], 'page': None}]
                for index, section in enumerate(sections):
                    search_id = document['id'] + ':' + str(index)
                    searchable.append({'id': search_id, 'name': document['name'], 'text': section['text']})
                    metadata[search_id] = ({key: document[key] for key in keys}, section.get('page'))
            snapshot = (SearchIndex(searchable), metadata, len(rows))
            # Drop older dates and revisions so stale caches do not retain text.
            for key in list(INDEX_CACHE):
                if key[-2:] != cache_key[-2:]:
                    del INDEX_CACHE[key]
            INDEX_CACHE[cache_key] = snapshot
        index, metadata, total_documents = snapshot
        search_limit = max(limit, 20) if department == 'all' else limit
        point = requested_point(question)
        scoped = scoped_quotation(question)
        searched_ids = metadata.keys()
        literal_request = point or scoped or requested_literal(question)
        needs_email = not literal_request and requests_email_address(question)
        contact_field = None if literal_request else requested_contact_field(question)
        if (needs_email and not index.has_email_address) or (contact_field and contact_field not in index.contact_fields):
            results = []
        elif point or scoped:
            title, number, phrase = scoped if scoped else (point[1], point[0], None)
            allowed_ids = {doc_id for doc_id,(doc,_) in metadata.items()
                           if not title or (doc['title'] or '').casefold() == title.casefold()}
            results = index.point_hits(number, allowed_ids, phrase)
            searched_ids = allowed_ids
        elif not literal_request and department != 'all' and _RFI.search(question):
            # A nearby project step cannot substantiate an RFI rule. Only send the
            # numbered provision that actually mentions the requested instrument.
            results = []
            seen = set()
            for phrase in ('RFI', 'Request for Information'):
                for hit in index.point_hits(None, searched_ids, phrase):
                    key = (hit['document_id'], hit['literal_excerpt'])
                    if _RFI.search(hit['literal_excerpt']) and key not in seen:
                        seen.add(key)
                        results.append(dict(hit, candidate_only=True))
            if not results and department == 'technical' and budget_rfi_question(question):
                # Cite the complete numbered provision, including unnumbered continuations.
                # An omission in this provision says nothing about other processes.
                budget_rules = index.point_hits(None, searched_ids, _BUDGET_BAN)
                unique = {(hit['document_id'], hit['literal_excerpt']): hit for hit in budget_rules}
                if len(unique) == 1:
                    hit = next(iter(unique.values()))
                    if not _RFI.search(hit['literal_excerpt']):
                        results = [dict(hit, budget_rule_without_rfi=True)]
        else:
            shared = index.shared_assignment(question) if model_candidates and department == 'all' else []
            intake = index.intake_deadline() if department == 'security' and asks_calendar_intake(question) else []
            duties = index.duty_candidates(question) if model_candidates and department!='all' and os.environ.get('ASSISTANT_EXTRACTIVE_QWEN')=='1' else []
            qualified = []
            if model_candidates and department == 'all' and '(' in question and missing_condition(question):
                match = index.participant_list_hit(question)
                if match:
                    qualified = [dict(match, qualified_condition=True)]
            matched = []
            if model_candidates and department != 'all' and os.environ.get('ASSISTANT_EXTRACTIVE_QWEN') == '1':
                matched = index.matching_provision(question, metadata.keys())
            # A partial premise cannot promote a source to a unique operational answer.
            # Keep the ordinary search and verifier, then qualify any verified citation to that rule.
            partial = matched[0] if matched and matched[0].get('additional_condition') else None
            if partial:
                matched = []
            exceptions = presale_exception_candidates(index, searched_ids, question) if presale else []
            results = exceptions or shared or intake or matched or duties or qualified or ranked_results(index, metadata, question, department, search_limit)
            subjects = process_subjects(question)
            if (subjects and model_candidates and department != 'all' and not requested_literal(question)
                    and not any(all(term in c['quote'].casefold() for term in subjects)
                                for hit in results for c in hit.get('citations', []))):
                results = index.numbered_candidates(question, subjects=subjects)
            if (model_candidates and not results and department != 'all' and not requested_literal(question)):
                results = index.numbered_candidates(question, subjects=subjects)
                value = local_model._requested_value_pattern(question)
                if value:
                    results = [hit for hit in results if re.search(value, hit['literal_excerpt'].casefold().replace('ё','е'))]
                if contact_field:
                    results = filter_requested_contact(question, results)
            if partial:
                for hit in results:
                    if hit['document_id']==partial['document_id'] and partial['citations'][0] in hit['citations']:
                        hit['conditional_citation'] = (partial['literal_excerpt'], partial['additional_condition'])
        if (re.search(r'трудов\w* договор',question,re.I) and len(contract_subqueries(question))<=1
                and not (point or scoped or requested_literal(question))):
            results = [hit for hit in results if any(re.search(r'трудов\w* договор',c['quote'],re.I)
                                                     for c in hit.get('citations',[])) or
                       re.search(r'трудов\w* договор',hit.get('literal_excerpt',''),re.I)]
        if needs_email:
            results = [hit for hit in results if any(EMAIL_ADDRESS.search(c['quote']) for c in hit.get('citations', []))]
        for result in results:
            document, page = metadata[result['document_id']]
            result['page'] = page
            result['department'] = detect_department(document['title'] + ' ' + result['name'])
            result.update({key: document[key] for key in ('title', 'version', 'status', 'effective_from', 'effective_until', 'owner', 'source_url', 'original_available')})
        # A display limit must not hide that the same point exists in other departments.
        # The chat payload resolves ambiguity from all exact matches and slices its visible list.
        if department == 'all' and not (point and include_coverage):
            results = diversify_departments(results, limit)
        if (allow_unscoped_assignment and department == 'all' and model_candidates and results and not literal_request
                and not any(hit.get('shared_assignment') for hit in results)
                and os.environ.get('ASSISTANT_EXTRACTIVE_QWEN') == '1'):
            results = index.qualified_assignment(question, results) or results
        for result in results:
            result['document_id'] = metadata[result['document_id']][0]['id']
        if include_coverage:
            searched = len({metadata[doc_id][0]['id'] for doc_id in searched_ids})
            return results, {'searched_documents': searched, 'available_documents': total_documents}
        return results


def ranked_results(index, metadata, question, department, search_limit):
    if department != 'all' and '?' in question:
        precise = index.scoped_employee_rule(question)
        if precise:
            return precise
    role_wording = scoped_role_wording(question, DEPARTMENT_LABELS.get(department))
    results = index.assigned_actor_hits(role_wording or question, search_limit, department)
    if not results:
        results = index.exact_condition_hits(question, search_limit)
    scoped_hint = None
    if results and department == 'all':
        # A different directorate may assign the same task using different wording.
        # Only resolve a detailed predicate if another document has no closely
        # overlapping sentence. Keep broad ownership questions departmental.
        task_words = set(re.findall(r'[а-яёa-z]{3,}', strip_polite_intro(question).lower())) - {
            'кто','отвечает','для','при','или','также','согласно','которые','проекта','проекту'}
        ambiguous = len(task_words) < 6 or 'субподряд' in question.lower()
        exact_docs = {h['document_id'] for h in results}
        if len(exact_docs) == 1 and not ambiguous:
            ambiguous = any(len(task_words.intersection(re.findall(r'[а-яёa-z]{3,}', text.lower()))) >= .7 * len(task_words)
                            for doc, _, _, text, _, _ in index.passages if doc not in exact_docs)
        if ambiguous:
            if len(results) == 1:
                scoped_hint = results[0]
            results = []
    if not results:
        results = index.search(role_wording or question, limit=search_limit)
    literal = requested_literal(question)
    rewritten, glossary_corrections = (question, {}) if literal else rewrite_query(question)
    # A client and a customer are not always the same legal party. Use
    # this only as a disclosed retrieval fallback when exact search fails;
    # the model still receives the original question and must verify it.
    if not results and not literal:
        customer_rewritten, customer_changes = customer_query_fallback(rewritten)
        if customer_changes:
            rewritten = customer_rewritten
            glossary_corrections.update(customer_changes)
    if glossary_corrections:
        alternate = index.search(rewritten, limit=search_limit)
        for result in alternate:
            result['corrections'] = {**result.get('corrections', {}), **glossary_corrections}
        # Preserve the exact wording's ranking while giving the glossary
        # form a chance; either set can have unique evidence.
        merged, seen = [], set()
        for position in range(max(len(results), len(alternate))):
            for group in (results, alternate):
                if position >= len(group):
                    continue
                item = group[position]
                key = (item['document_id'], item['chunk'])
                if key not in seen:
                    seen.add(key)
                    merged.append(item)
        results = merged[:search_limit]
    if department == 'all' and not literal:
        if budget_rfi_question(question):
            provisions = index.submission_candidates(question, search_limit)
            if len({detect_department(metadata[h['document_id']][0]['title']) for h in provisions}) > 1:
                return provisions
        alternatives = index.start_without_estimate(question, search_limit)
        if len({detect_department(metadata[h['document_id']][0]['title']) for h in alternatives}) > 1:
            results = alternatives
            scoped_hint = None
    elif department != 'all' and re.fullmatch(
            r'(?:если смету (?:ещ[её] )?не согласовали,? можно (?:ли )?(?:начать|начинать) работы'
            r'|можно ли (?:начать|начинать) работы без согласованной сметы)(?: или нельзя)?[?!.]?',
            strip_polite_intro(question).lower().strip()):
        permissions = index.start_without_estimate(question, search_limit)
        if len(permissions) == 1:
            permissions[0]['exact_scoped_point'] = True
            results = permissions
    if department != 'all' and not literal and 'инициировать' in question.casefold():
        deadline = index.relative_application_deadline(question)
        if deadline:
            results = deadline
    if department != 'all' and not literal and '(' in question:
        completed = index.participant_list_hit(question)
        if completed:
            results = [completed]
    if not results and not literal and department != 'all':
        results = index.conversational_candidates(question, search_limit)
    if not results and not literal:
        results = index.submission_candidates(question, search_limit)
    if scoped_hint is not None:
        scoped_hint['scoped_hint'] = True
        results = [scoped_hint] + [hit for hit in results if
                    (hit['document_id'], hit['chunk']) != (scoped_hint['document_id'], scoped_hint['chunk'])]
    return filter_requested_contact(question, results)


def filter_requested_contact(question, results):
    required = None
    if re.search(r'какой (?:внутренний телефон|личный номер мобильного)|личный номер (?:мобильного )?телефона', question, re.I):
        required = r'(?:телефон|мобил|тел\.|доб\.|добавочн)[^.!?\n]{0,40}\d[\d() -]*\d'
    elif re.search(r'личный домашний адрес', question, re.I):
        required = r'(?:домашний адрес|адрес проживания)[^!?\n]{0,100}\d'
    elif re.search(r'почтовый индекс домашнего адреса', question, re.I):
        required = r'\b\d{6}\b'
    elif re.search(r'в каком кабинете работает', question, re.I):
        required = r'каб(?:инет[а-яё]*|\.)\s*(?:№\s*)?\d+'
    if required:
        # Keep explicit negative rules and legitimate address formats for final verification.
        negative = r'(?:телефон|адрес|кабинет|индекс)\w*[^.!?\n]{0,60}\bне (?:указ|назнач|публику|сообщ|предостав|определ|установ)'
        if requested_contact_field(question) == 'home':
            required += r'|(?:домашний адрес|адрес проживания)[^.!?\n]{0,70}(?:город|деревня|село|пос[её]лок|улица)'
        results = [r for r in results if re.search(required + '|' + negative, r['text'], re.I)]
    return results


def validate_metadata(fields):
    result = {}
    for key, max_length in (('title', 200), ('version', 100), ('owner', 200), ('source_url', 2000), ('effective_from', 10), ('effective_until', 10)):
        value = fields.get(key, '')
        if not isinstance(value, str):
            raise ValueError('Некорректные сведения о документе.')
        value = value.strip()
        if len(value) > max_length or any(ord(c) < 32 for c in value):
            raise ValueError('Слишком длинные или некорректные сведения о документе.')
        result[key] = value
    status = fields.get('status', 'unknown') or 'unknown'
    if status not in ('current', 'outdated', 'unknown'):
        raise ValueError('Некорректный статус документа.')
    result['status'] = status
    for key in ('effective_from', 'effective_until'):
        if result[key]:
            try:
                parsed = date.fromisoformat(result[key])
                if parsed.isoformat() != result[key]:
                    raise ValueError()
            except ValueError:
                raise ValueError('Укажите дату в формате ГГГГ-ММ-ДД.')
    if result['effective_from'] and result['effective_until'] and result['effective_until'] < result['effective_from']:
        raise ValueError('Дата окончания действия не может быть раньше даты начала.')
    if result['source_url']:
        try:
            url = urlsplit(result['source_url'])
            if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or any(c.isspace() for c in result['source_url']):
                raise ValueError()
        except ValueError:
            raise ValueError('Ссылка на оригинал должна начинаться с http:// или https:// без пароля.')
    return result


def generate_answer(question, results):
    """Return a verbatim extract; no model or external process is called."""
    if not results:
        return None, 'Недостаточно подходящих фрагментов для выдержки.'
    excerpt = (results[0].get('literal_excerpt') or results[0]['text']).strip()
    if not excerpt:
        return None, 'В найденном фрагменте нет текста.'
    # This is a source quotation, not an AI-generated conclusion. The source
    # may be irrelevant, stale, or incomplete and must be checked by the user.
    return 'Выдержка из источника: «' + excerpt + '» [1]', None


class Handler(BaseHTTPRequestHandler):
    server_version = 'LocalAssistant/0.2'

    def log_message(self, fmt, *args):
        pass  # Do not log document contents, filenames, or user questions.

    def json_response(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def error_json(self, status, message):
        self.json_response(status, {'error': message})

    def allowed_request(self):
        host = self.headers.get('Host', '')
        origin = self.headers.get('Origin')
        allowed_hosts = (f'127.0.0.1:{PORT}', f'localhost:{PORT}')
        return host in allowed_hosts and (not origin or origin in tuple('http://' + h for h in allowed_hosts))

    def read_body(self, max_size):
        try:
            length = int(self.headers.get('Content-Length', '-1'))
        except ValueError:
            raise ValueError('Некорректный размер запроса.')
        if length < 0 or length > max_size:
            raise ValueError('Запрос слишком большой или его размер не указан.')
        return self.rfile.read(length)

    def do_GET(self):
        if not self.allowed_request():
            return self.error_json(403, 'Запрос с другого сайта запрещён.')
        path = urlsplit(self.path).path
        if path == '/api/settings/employee-mail':
            with connect() as db:
                enabled = db.execute("SELECT value FROM app_settings WHERE key='employee_mail_enabled'").fetchone()[0]=='1'
            return self.json_response(200, {'enabled':enabled})
        if path == '/api/model-usage':
            if os.environ.get('ASSISTANT_USAGE_METRICS', '0') != '1':
                return self.json_response(200, {'enabled':False, 'items':[], 'truncated':False})
            try:
                with connect() as db:
                    rows = db.execute('''SELECT day,model,requests,calls,input_tokens,output_tokens,unknown_calls,
                                         incomplete_requests,elapsed_ms FROM model_usage_daily
                                         ORDER BY day DESC,model LIMIT 731''').fetchall()
                return self.json_response(200, {'enabled':True, 'items':[dict(row) for row in rows[:730]],
                                                'truncated':len(rows) > 730})
            except sqlite3.Error:
                return self.error_json(503, 'Не удалось прочитать агрегированные показатели.')
        if path == '/api/integration-status':
            try:
                return self.integration_status()
            except (OSError, sqlite3.Error):
                return self.error_json(503, 'Не удалось проверить состояние базы документов.')
        if path == '/api/documents' or re.fullmatch(r'/api/documents/[0-9a-f]{32}/file', path):
            try:
                allowed = permitted_hashes()
            except CorpusConfigurationError as exc:
                return self.error_json(503, str(exc))
        quality_match = re.fullmatch(r'/api/quality-requests/([0-9a-f]{32})', path)
        if quality_match:
            with connect() as db:
                item = db.execute('SELECT id, created_at, status FROM quality_requests WHERE id=?', (quality_match.group(1),)).fetchone()
                replies = db.execute('SELECT COUNT(*) AS count FROM quality_replies WHERE request_id=? AND status=?', (quality_match.group(1), 'unverified')).fetchone()['count']
                try:
                    approved = quality_supplements.for_request(db, quality_match.group(1))
                except CorpusConfigurationError as exc:
                    return self.error_json(503, str(exc))
            if not item:
                return self.error_json(404, 'Обращение не найдено.')
            return self.json_response(200, {'request': dict(item), 'unverified_replies': replies, **({'approved_answer': approved} if approved else {})})
        if path == '/api/documents':
            with connect() as db:
                rows = db.execute('SELECT d.id, d.name, d.created_at, d.title, d.version, d.status, d.effective_from, d.effective_until, d.owner, d.source_url, d.original IS NOT NULL AS original_available, d.content_sha256, (SELECT COUNT(*) - 1 FROM documents AS other WHERE other.name = d.name) AS same_name_count FROM documents AS d ORDER BY d.created_at DESC').fetchall()
            if allowed is not None:
                rows = [row for row in rows if row['content_sha256'] in allowed]
            return self.json_response(200, {'documents': [dict(row) for row in rows]})
        match = re.fullmatch(r'/api/documents/([0-9a-f]{32})/file', path)
        if match:
            with connect() as db:
                row = db.execute('SELECT name, original, content_sha256 FROM documents WHERE id = ?', (match.group(1),)).fetchone()
            if not row or row['original'] is None or (allowed is not None and (row['content_sha256'] not in allowed or hashlib.sha256(row['original']).hexdigest() != row['content_sha256'])):
                return self.error_json(404, 'Оригинал этого документа недоступен.')
            from urllib.parse import quote
            data = row['original']
            self.send_response(200)
            self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(row['name'], safe=''))
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.end_headers()
            return self.wfile.write(data)
        if path in ('/', '/index.html', '/static/style.css', '/static/app.js'):
            file = STATIC / ('index.html' if path in ('/', '/index.html') else path.rsplit('/', 1)[-1])
            try:
                content = file.read_bytes()
            except FileNotFoundError:
                return self.error_json(404, 'Страница не найдена.')
            self.send_response(200)
            self.send_header('Content-Type', (mimetypes.guess_type(str(file))[0] or 'application/octet-stream') + '; charset=utf-8')
            self.send_header('Content-Length', str(len(content)))
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            return self.wfile.write(content)
        self.error_json(404, 'Не найдено.')

    def integration_status(self):
        try:
            allowed = permitted_hashes()
        except CorpusConfigurationError:
            corpus = {'mode': 'restricted', 'state': 'configuration_required', 'loaded': 0, 'required': 4}
        else:
            with connect() as db:
                rows = db.execute('SELECT content_sha256, original FROM documents').fetchall()
            if allowed is None:
                corpus = {'mode': 'development', 'state': 'development', 'loaded': len(rows), 'required': None}
            else:
                matches = [row for row in rows if row['content_sha256'] in allowed]
                valid = {row['content_sha256'] for row in matches if row['original'] is not None and
                         hashlib.sha256(row['original']).hexdigest() == row['content_sha256']}
                complete = len(matches) == 4 and valid == allowed
                corpus = {'mode': 'restricted', 'state': 'ready' if complete else 'incomplete',
                          'loaded': len(valid), 'required': 4}
        try:
            MailConfig.from_environment()
            mail = 'configured'
        except MailConfigurationError:
            mail = 'not_configured'
        try:
            InboxConfig.from_environment()
            incoming = 'configured'
        except InboxConfigurationError:
            incoming = 'not_configured'
        with connect() as db:
            enabled = db.execute("SELECT value FROM app_settings WHERE key='incoming_mail_enabled'").fetchone()['value'] == '1'
            employee_enabled = db.execute("SELECT value FROM app_settings WHERE key='employee_mail_enabled'").fetchone()[0]=='1'
        return self.json_response(200, {'employee_mail':{'enabled':employee_enabled,'address':os.environ.get('EMPLOYEE_MAIL_FROM','')}, 'corpus': corpus, 'mail': {'state': mail, 'connection_checked': False},
            'incoming_mail': {'state': incoming, 'connection_checked': False, 'enabled': enabled},
            'local_model': {'enabled': local_model.enabled(), 'connection_checked': False},
            'confluence': {'state': 'not_implemented'}, 'expert_replies': {'state': 'unverified_only','publication':'manual_approval'}})

    def do_POST(self):
        if not self.allowed_request():
            return self.error_json(403, 'Запрос с другого сайта запрещён.')
        path = urlsplit(self.path).path
        try:
            if path == '/api/documents':
                self.upload()
            elif path == '/api/search':
                self.search_documents()
            elif path == '/api/search-stream':
                self.search_documents(stream=True)
            elif path == '/api/quality-requests':
                self.create_quality_request()
            elif path in ('/api/settings/incoming-mail','/api/settings/employee-mail'):
                self.set_incoming_mail('employee_mail_enabled' if path.endswith('employee-mail') else 'incoming_mail_enabled')
            elif re.fullmatch(r'/api/quality-requests/[0-9a-f]{32}/sync', path):
                self.sync_quality_replies(path.split('/')[3])
            else:
                self.error_json(404, 'Не найдено.')
        except CorpusConfigurationError as exc:
            self.error_json(503, str(exc))
        except (ValueError, UnicodeError) as exc:
            self.error_json(400, str(exc) or 'Не удалось обработать запрос.')
        except Exception:
            self.error_json(500, 'Не удалось обработать запрос. Попробуйте ещё раз.')

    def upload(self):
        content_type = self.headers.get('Content-Type', '')
        if not content_type.lower().startswith('multipart/form-data;'):
            raise ValueError('Выберите файл для загрузки.')
        body = self.read_body(MAX_BODY)
        envelope = b'Content-Type: ' + content_type.encode('ascii') + b'\r\nMIME-Version: 1.0\r\n\r\n' + body
        msg = BytesParser(policy=default).parsebytes(envelope)
        if not msg.is_multipart():
            raise ValueError('Не удалось прочитать загруженный файл.')
        parts = list(msg.iter_parts())
        files = [p for p in parts if p.get_param('name', header='content-disposition') == 'file']
        if len(files) != 1:
            raise ValueError('Загрузите один файл.')
        part = files[0]
        name = (part.get_filename() or '').replace('\\', '/').split('/')[-1].strip()
        if not name or len(name) > 255 or any(ord(c) < 32 for c in name) or Path(name).suffix.lower() not in ('.txt', '.md', '.docx', '.pdf'):
            raise ValueError('Поддерживаются файлы TXT, MD, DOCX и PDF.')
        data = part.get_payload(decode=True) or b''
        if len(data) > MAX_UPLOAD:
            raise ValueError('Максимальный размер файла — 10 МБ.')
        fields = {}
        for item in parts:
            key = item.get_param('name', header='content-disposition')
            if key in ('title', 'version', 'status', 'effective_from', 'effective_until', 'owner', 'source_url', 'allow_duplicate'):
                if key in fields or item.get_filename():
                    raise ValueError('Некорректные сведения о документе.')
                fields[key] = (item.get_payload(decode=True) or b'').decode('utf-8')
        allow_duplicate = fields.pop('allow_duplicate', 'false')
        if allow_duplicate not in ('true', 'false'):
            raise ValueError('Некорректный параметр повторной загрузки.')
        meta = validate_metadata(fields)
        digest = hashlib.sha256(data).hexdigest()
        allowed = permitted_hashes()
        if allowed is not None and digest not in allowed:
            raise ValueError('Документ не входит в список четырёх разрешённых регламентов.')
        if allowed is not None:
            allow_duplicate = 'false'
        extracted = extract_document(name, data)
        text = extracted['text'].strip()
        sections_json = json.dumps(extracted['sections'], ensure_ascii=False) if Path(name).suffix.lower() == '.pdf' else ''
        if not text:
            raise ValueError('В файле не найден текст.')
        doc = {'id': uuid4().hex, 'name': name, 'created_at': datetime.now(timezone.utc).isoformat(), **meta, 'original_available': True}
        duplicate = None
        with INDEX_LOCK:
            with connect() as db:
                # Serializes the check and insert across threads and processes.
                # A unique digest would prevent explicit copies and break
                # migration of databases that already contain duplicates.
                db.execute('BEGIN IMMEDIATE')
                if allow_duplicate != 'true':
                    duplicate = db.execute(
                        'SELECT id, name, title FROM documents WHERE content_sha256=? ORDER BY created_at, id LIMIT 1',
                        (digest,)).fetchone()
                if duplicate is None:
                    doc['same_name_count'] = db.execute('SELECT COUNT(*) FROM documents WHERE name=?', (name,)).fetchone()[0]
                    db.execute('INSERT INTO documents (id, name, text, created_at, title, version, status, effective_from, effective_until, owner, source_url, original, sections_json, content_sha256) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                               (doc['id'], name, text, doc['created_at'], meta['title'], meta['version'], meta['status'], meta['effective_from'], meta['effective_until'], meta['owner'], meta['source_url'], data, sections_json, digest))
            if duplicate is None:
                clear_search_cache()
        if duplicate is not None:
            return self.json_response(409, {'error': 'Такой файл уже загружен. Можно использовать существующий документ или явно сохранить копию.',
                                            'code': 'duplicate', 'existing_document': dict(duplicate)})
        self.json_response(201, {'document': doc})

    allowed_employee = staticmethod(employee_mail.allowed_employee)

    def create_quality_request(self):
        if not self.headers.get('Content-Type', '').lower().startswith('application/json'):
            raise ValueError('Некорректный формат запроса.')
        try:
            payload = json.loads(self.read_body(32 * 1024))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError('Некорректный запрос.') from exc
        if not isinstance(payload, dict):
            raise ValueError('Некорректный запрос.')
        request_id, question, context = payload.get('id'), payload.get('question'), payload.get('context', '')
        if not isinstance(request_id, str) or not re.fullmatch(r'[0-9a-f]{32}', request_id):
            raise ValueError('Некорректный номер обращения.')
        if not isinstance(question, str) or not question.strip() or len(question) > 4000:
            raise ValueError('Введите вопрос длиной до 4000 символов.')
        if not isinstance(context, str) or len(context) > 12000:
            raise ValueError('Контекст обращения слишком длинный.')
        question, context = question.strip(), context.strip()
        recipient = employee_mail.chat_recipient(payload)
        # Atomic reservation prevents simultaneous retries from sending twice.
        with connect() as db:
            db.execute('BEGIN IMMEDIATE')
            employee_mail.setup_chat_notifications(db)  # Also migrate existing jury sessions.
            existing = db.execute('SELECT id, question, context, created_at, status FROM quality_requests WHERE id=?', (request_id,)).fetchone()
            if existing:
                saved = db.execute('SELECT recipient FROM chat_notifications WHERE ticket=?', (request_id,)).fetchone()
                if (existing['question'] != question or existing['context'] != context
                        or (saved['recipient'] if saved else '') != recipient):
                    return self.error_json(409, 'Номер обращения уже используется для другого вопроса.')
                return self.json_response(200, {'request': {k: existing[k] for k in ('id','created_at','status')}})
            try:
                config = MailConfig.from_environment()
            except MailConfigurationError:
                return self.error_json(503, 'Почта службы качества не настроена. Письмо не отправлено.')
            if recipient:
                if not self.allowed_employee(recipient):
                    return self.error_json(400, 'Адрес не входит в список ящиков сотрудников. Проверьте адрес или отключите копию.')
                if db.execute("SELECT value FROM app_settings WHERE key='employee_mail_enabled'").fetchone()[0] != '1':
                    return self.error_json(400, 'Почтовый канал сотрудников выключен. Включите канал или отключите копию.')
                db.execute('INSERT INTO chat_notifications(ticket,recipient) VALUES(?,?)', (request_id, recipient))
            created_at = datetime.now(timezone.utc).isoformat()
            db.execute('INSERT INTO quality_requests (id, question, context, created_at, status) VALUES (?, ?, ?, ?, ?)',
                       (request_id, question, context, created_at, 'sending'))
        try:
            result = send_question(config, 'Q-' + request_id, question, context)
        except Exception:
            result = 'uncertain'
        if result not in ('accepted', 'rejected', 'uncertain'):
            result = 'uncertain'
        with connect() as db:
            db.execute('UPDATE quality_requests SET status=? WHERE id=?', (result, request_id))
        self.json_response(201, {'request': {'id': request_id, 'created_at': created_at, 'status': result}})

    def sync_quality_replies(self, request_id):
        with connect() as db:
            request = db.execute('SELECT status FROM quality_requests WHERE id=?', (request_id,)).fetchone()
            enabled = db.execute("SELECT value FROM app_settings WHERE key='incoming_mail_enabled'").fetchone()['value'] == '1'
            approved = quality_supplements.for_request(db, request_id)
        if approved:
            return self.json_response(200, {'approved_answer':approved,'unverified_replies':0,'replies':[],'scan_truncated':False})
        if not request:
            return self.error_json(404, 'Обращение не найдено.')
        if not enabled:
            return self.error_json(403, 'Получение писем выключено в настройках. Почта не проверялась.')
        if request['status'] not in ('accepted', 'uncertain', 'sending'):
            return self.error_json(409, 'Письмо не было принято сервером. Входящие ответы не проверялись.')
        try:
            config = InboxConfig.from_environment()
        except InboxConfigurationError:
            return self.error_json(503, 'Входящая почта не настроена. Ответы не проверялись.')
        try:
            candidates, truncated = fetch_candidates(config, request_id)
        except InboxError:
            return self.error_json(502, 'Не удалось проверить входящую почту. Попробуйте позже.')
        with connect() as db:
            db.execute('BEGIN IMMEDIATE')
            enabled = db.execute("SELECT value FROM app_settings WHERE key='incoming_mail_enabled'").fetchone()['value'] == '1'
            if not enabled:
                return self.error_json(403, 'Получение писем выключено. Результаты проверки не сохранены.')
            for candidate in candidates:
                db.execute('INSERT OR IGNORE INTO quality_replies (request_id, digest, body, received_at, status) VALUES (?, ?, ?, ?, ?)',
                           (request_id, candidate['digest'], candidate['body'], datetime.now(timezone.utc).isoformat(), 'unverified'))
            rows = db.execute('SELECT body, received_at FROM quality_replies WHERE request_id=? AND status=? ORDER BY received_at DESC, digest LIMIT 20', (request_id, 'unverified')).fetchall()
            count = db.execute('SELECT COUNT(*) AS count FROM quality_replies WHERE request_id=? AND status=?', (request_id, 'unverified')).fetchone()['count']
        self.json_response(200, {'unverified_replies': count, 'replies': [dict(row) for row in rows], 'scan_truncated': truncated})

    def set_incoming_mail(self, setting):
        if not self.headers.get('Content-Type', '').lower().startswith('application/json'):
            raise ValueError('Некорректный формат запроса.')
        try:
            obj = json.loads(self.read_body(1024))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('Некорректные настройки.') from None
        if not isinstance(obj, dict) or set(obj) != {'enabled'} or type(obj['enabled']) is not bool:
            raise ValueError('Укажите, включено ли получение писем.')
        with connect() as db:
            db.execute("UPDATE app_settings SET value=? WHERE key=?", ('1' if obj['enabled'] else '0',setting))
        self.json_response(200, {'enabled': obj['enabled']})

    def search_documents(self, stream=False):
        permitted_hashes()  # Fail before starting an event stream if configuration is missing.
        body = self.read_body(32 * 1024)
        try:
            obj = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError('Некорректный запрос.')
        question = obj.get('question') if isinstance(obj, dict) else None
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise ValueError('Введите вопрос длиной до 2000 символов.')
        clarification = obj.get('clarification', '')
        if not isinstance(clarification, str) or len(clarification) > 1000:
            raise ValueError('Уточнение должно быть текстом длиной до 1000 символов.')
        clarification = ' '.join(clarification.split())
        requested_scope = obj.get('scope','ask')
        if requested_scope not in ('ask','other','regulations','legal'):
            raise ValueError('Некорректная тема вопроса.')
        route = legal_search.classify(question, clarification, requested_scope)
        original_question = question
        if route == 'mixed':
            question = legal_search.corporate_part(question)
        incomplete = missing_condition(question)
        search_question = (question.rstrip('?!.… ') + ' ' + clarification) if incomplete and clarification else question
        point = requested_point(question)
        if point and not point[1] and clarification:
            title = clarification.rsplit(';', 1)[-1].strip().strip('«»')
            if not title or len(title) > 200 or any(ch in title for ch in '«»'):
                raise ValueError('Укажите полное название одного регламента.')
            search_question = f'Покажите пункт {point[0]} регламента «{title}»'
        status_filter = obj.get('status', 'all')
        if status_filter not in ('all', 'current'):
            raise ValueError('Некорректный фильтр документов.')
        department = obj.get('department', 'all')
        if department not in ('all', *DEPARTMENT_LABELS):
            raise ValueError('Некорректное подразделение.')
        scoped = scoped_quotation(question)
        inferred = detect_department(scoped[0]) if scoped else (
            None if requested_literal(question) else detect_department(question))
        if inferred and department != 'all' and department != inferred:
            raise ValueError('Подразделение в вопросе отличается от выбранного в настройках. Уточните подразделение и повторите поиск.')
        if department == 'all' and inferred:
            department = inferred
        generate = obj.get('generate_answer', False)
        if not isinstance(generate, bool):
            raise ValueError('Некорректный параметр модели.')
        generate_model = obj.get('generate_model', False)
        if not isinstance(generate_model, bool):
            raise ValueError('Некорректный параметр локальной модели.')
        limit = obj.get('limit', 5)
        if type(limit) is not int or limit not in (3, 5, 10):
            raise ValueError('Выберите количество фрагментов: 3, 5 или 10.')

        def prepare(emit):
            base = {'filters':dict(department=department,status=status_filter,limit=limit),'results':[],'glossary':[]}
            legal = None
            if route=='scope_clarification':
                base['model_answer']={'status':'clarify','method':'rule',
                    'question':'Вы хотите узнать, кто подписывает договор внутри компании, или кто должен подписать его по закону?'}
                return base
            if route in ('legal','mixed'):
                emit('status', {'message':'Проверяю статью в открытом правовом источнике…'})
                legal = legal_search.lookup(original_question, clarification)
                if route=='legal':
                    base['legal']=legal
                    if legal['status']=='clarify':
                        base['model_answer']={'status':'clarify','method':'rule','route':'legal','question':legal['message']}
                    return base
            if route=='manager':
                base['model_answer']={'status':'manager','method':'rule','message':'По вопросам вне регламентов и права обратитесь к своему руководителю.'}
                return base
            emit('status', {'message':'Ищу в документах…'})
            hits, coverage = run_search(search_question.strip(), status_filter, department, max(5, limit), include_coverage=True, model_candidates=generate_model,
                                        allow_unscoped_assignment=not clarification)
            emit('status', {'message':'Подготавливаю источники…'})
            payload = self._search_payload(search_question,hits,generate,department,limit,status_filter,coverage)
            self._apply_supplement(payload,question,clarification)
            if generate_model:
                emit('status', {'message':'Локальная модель готовит и проверяет ответ…'})
                self._add_model_answer(payload,question,clarification)
                self._align_excerpt(payload)
            if legal:
                if not hits and not payload.get('model_answer') and not payload.get('clarification'):
                    payload['model_answer']={'status':'insufficient','method':'rule','message':'Во внутренних регламентах ответ на корпоративную часть вопроса не подтверждён.'}
                payload.update(legal=legal,corporate_question=question)
            return payload

        if stream:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
            self.send_header('Cache-Control', 'no-store, no-transform')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            def emit(kind, data):
                payload = json.dumps({'type': kind, **data}, ensure_ascii=False)
                self.wfile.write(('data: ' + payload + '\n\n').encode('utf-8'))
                self.wfile.flush()
            try:
                payload = prepare(emit)
                safely_record_model_usage(payload, generate_model)
                emit('final', {'result': payload})
            except (BrokenPipeError, ConnectionResetError):
                return
            except CorpusConfigurationError as exc:
                try:
                    emit('error', {'message': str(exc)})
                except (BrokenPipeError, ConnectionResetError):
                    pass
            except Exception:
                try:
                    emit('error', {'message': 'Не удалось выполнить поиск. Попробуйте ещё раз.'})
                except (BrokenPipeError, ConnectionResetError):
                    pass
            return
        payload = prepare(self.search_status)
        safely_record_model_usage(payload, generate_model)
        self.json_response(200, payload)

    def search_status(self, kind, data):
        pass  # The ordinary JSON endpoint returns only the final result.

    @staticmethod
    def _apply_supplement(payload, question, clarification):
        filters = payload['filters']
        with connect() as db:
            supplement = quality_supplements.find(db, question, filters['department'], filters['status'], clarification)
        if supplement:
            for field in ('answer','answer_reference','answer_warning','clarification','model_answer'):
                payload.pop(field, None)
            payload['results'] = []
            payload.update(supplement)

    @staticmethod
    def _align_excerpt(payload):
        if not payload.get('answer'):
            return
        anchor = payload.get('answer_reference') or {}
        claims = (payload.get('model_answer') or {}).get('claims', [])
        if any(ref['source'] == anchor.get('source') and ref['point'] == anchor.get('point')
               for claim in claims for ref in claim.get('references', [])):
            return
        refs = {(r['source'], r['point'], r.get('citation_index')) for claim in claims for r in claim.get('references', [])}
        if len(refs) == 1:
            source, point, index = refs.pop()
            hits = payload.get('results', [])
            if (isinstance(index, int) and 1 <= source <= len(hits)
                    and 1 <= index <= len(hits[source - 1].get('citations', []))):
                citation = hits[source - 1]['citations'][index - 1]
                if citation['number'] == point and citation['quote'] in hits[source - 1]['text']:
                    payload['answer'] = f'Выдержка из источника: «{citation["quote"]}» [{source}]'
                    payload['answer_reference'] = {'source':source, 'point':point, 'citation_index':index}
                    warnings = source_status_warnings(f'[{source}]', hits)
                    payload['answer_warning'] = '; '.join(warnings)
                    return
        for key in ('answer', 'answer_reference', 'answer_warning'):
            payload.pop(key, None)

    @staticmethod
    def _add_model_answer(payload, question, clarification=''):
        if payload.get('clarification') and payload['results'] and payload['results'][0].get('scoped_hint'):
            hit = payload['results'][0]
            for i, citation in enumerate(hit.get('citations', []), 1):
                if citation['quote'] == hit.get('literal_excerpt') and citation['quote'] in hit['text']:
                    ref = dict(source=1, citation_index=i, point=citation['number'], quote=citation['quote'])
                    payload['model_answer'] = {'status':'draft','method':'rule','claims':[{
                        'text':'По регламенту «' + (hit.get('title') or hit['name']) + '». ' + citation['quote'],
                        'references':[ref]}], 'message':'Уточните подразделение, чтобы подтвердить применимость пункта. '
                        + ' '.join(source_status_warnings('[1]', payload['results']))}
                    break
        if payload.get('clarification') or payload.get('model_answer'):
            return
        if not scoped_quotation(question) and len(contract_subqueries(question)) > 1:
            payload['model_answer'] = {'status':'insufficient', 'message':'Задайте вопросы о разных видах договоров отдельно.'}
        elif not payload['results']:
            payload['model_answer'] = {'status':'insufficient', 'message':'По доступным регламентам не удалось подтвердить ответ на ваш вопрос.'}
        else:
            selected = payload.get('filters', {}).get('department')
            departments = {'dbrct':'ДБРЦТ', 'security':'Дирекция ИБ', 'technical':'Техническая дирекция'}
            hits = payload['results']
            qualified_duty = not clarification and selected == 'all' and len(hits) == 1 and hits[0].get('qualified_duty')
            if qualified_duty:
                selected = hits[0].get('department')
            payload['model_answer'] = local_model.make_draft(
                question.strip(), payload['results'], clarification=clarification,
                department_context=departments.get(selected, ''))
            if qualified_duty and payload['model_answer'].get('status') == 'draft':
                for claim in payload['model_answer']['claims']:
                    claim['text'] = f'По регламенту «{hits[0]["title"] or hits[0]["name"]}». ' + claim['text']
                payload['model_answer']['message'] += ' Если нужен порядок другого подразделения, уточните его.'
            if payload['model_answer'].get('status') == 'insufficient' and requests_email_address(question):
                payload['model_answer'].update(route='quality', message='Подтвердить запрошенный адрес по найденным пунктам не удалось. Обратитесь в службу качества.')
            claims = payload['model_answer'].get('claims', [])
            payload['glossary'] = find_terms(question, clarification, *(claim.get('text', '') for claim in claims if isinstance(claim, dict)))
            if payload['model_answer'].get('status') == 'draft':
                sources = sorted({ref['source'] for claim in payload['model_answer']['claims'] for ref in claim['references']})
                warnings = source_status_warnings(' '.join(f'[{number}]' for number in sources), payload['results'])
                if warnings:
                    payload['model_answer']['message'] += ' Актуальность источников не подтверждена: ' + '; '.join(warnings) + '.'
            elif payload['model_answer'].get('status') == 'clarify' and payload['model_answer'].get('references'):
                sources = sorted({ref['source'] for ref in payload['model_answer']['references']})
                warnings = source_status_warnings(' '.join(f'[{number}]' for number in sources), payload['results'])
                if warnings:
                    payload['model_answer']['message'] += ' Актуальность источников не подтверждена: ' + '; '.join(warnings) + '.'

    @staticmethod
    def _search_payload(question, results, generate, department, limit=5, status_filter='all', coverage=None):
        payload = {'results': results[:limit], 'filters': {'status': status_filter, 'department': department, 'limit': limit},
                   'glossary': find_terms(question)}
        if coverage is not None:
            payload['coverage'] = coverage
        if missing_question_subject(question):
            payload['results'] = []
            payload['model_answer'] = {'status':'support','method':'rule',
                'message':'Сообщение не содержит понятного вопроса о процессе. Обратитесь в службу поддержки компании и опишите ситуацию.'}
            return payload
        if len(results) == 1 and results[0].get('budget_rule_without_rfi'):
            citation = results[0]['citations'][0]
            number, quote = citation['number'], citation['quote']
            ref = dict(source=1, point=number, citation_index=1, quote=quote)
            payload['model_answer'] = {'status':'draft', 'method':'rule',
                'claims':[{'text':f'В п. {number} исключение для RFI не указано. Цитата: «{quote.strip()}»',
                           'references':[ref]}],
                'message':' '.join(source_status_warnings('[1]', results))}
            return payload
        if not results and security_presale_scope(question, department) and _RFI.search(question):
            payload['model_answer'] = {'status':'insufficient', 'method':'rule', 'route':'quality',
                'message':'В выбранном регламенте пресейла Дирекции ИБ не удалось подтвердить правило о RFI. Обратитесь в службу качества.'}
            return payload
        if not results and requests_email_address(question) and not (requested_literal(question) or requested_point(question) or scoped_quotation(question)):
            payload['model_answer'] = {'status':'insufficient','method':'rule','route':'quality',
                'message':'Подтвердить электронный адрес ответственного по доступным регламентам не удалось. Обратитесь в службу качества.'}
            return payload
        if (not results and department == 'all' and not requests_email_address(question)
                and re.search(r'смет|субподряд|конкурс|бюджетн\w* оценк', question, re.I)
                and re.search(r'(?:дирекци|подразделени|отдел|направлени).{0,55}(?:неизвест|не (?:назва|назнач|определ)|выясня)'
                              r'|(?:не зна[юе]|до определения).{0,30}(?:дирекци|подразделени|отдел|направлени)', question, re.I)):
            payload['clarification'] = {'question':'К какому подразделению относится вопрос?',
                                        'options':[{'id':k,'label':v} for k,v in DEPARTMENT_LABELS.items()]}
            return payload
        if len(results) == 1 and results[0].get('intake_workday'):
            citation = results[0]['citations'][0]
            ref = dict(source=1, point=citation['number'], citation_index=1, quote=citation['quote'])
            message = 'Для проверки срока в календарных днях нужны дата назначения и рабочий календарь.'
            warnings = source_status_warnings('[1]', results)
            payload['model_answer'] = {'status':'draft','method':'rule',
                'claims':[{'text':citation['quote'],'references':[ref]}],
                'message':' '.join([message, *warnings])}
            return payload
        scoped = scoped_quotation(question)
        if scoped and not results:
            title, number, _ = scoped
            where = (' в п. ' + number if number else ' в пронумерованных пунктах') + ' регламента «' + title + '»'
            payload['model_answer'] = {'status':'insufficient', 'method':'rule',
                'message':'Подтвердить точную цитату' + where + ' по доступным источникам не удалось.'}
            return payload
        point = requested_point(question)
        if point and len(results) > 1 and len({r.get('department') for r in results}) == 1:
            titles = sorted({r.get('title') or r['name'] for r in results})
            payload['model_answer'] = {
                'status':'clarify', 'method':'rule',
                'question':'В каком регламенте нужен пункт ' + point[0] + '? Укажите полное название: ' + ' или '.join(titles) + '.',
                'message':'Один номер встречается в нескольких источниках.'}
            return payload
        if point and len(results) == 1 and results[0]['literal_excerpt'].endswith(':'):
            payload['model_answer'] = {'status':'insufficient', 'method':'rule',
                'message':'Пункт вводит перечень. Откройте оригинал по найденному источнику, чтобы прочитать его целиком.'}
            return payload
        condition = '' if scoped else missing_condition(question)
        if condition and department == 'all' and len(results) == 1 and results[0].get('qualified_condition'):
            hit = results[0]
            for i, citation in enumerate(hit.get('citations', []), 1):
                if citation['quote'] == hit.get('literal_excerpt') and citation['quote'] in hit['text']:
                    ref = dict(source=1, point=citation['number'], citation_index=i, quote=citation['quote'])
                    payload['model_answer'] = {'status':'draft','method':'rule',
                        'claims':[{'text':f'По регламенту «{hit["title"] or hit["name"]}». ' + citation['quote'],
                                   'references':[ref]}],
                        'message':'Если вопрос касается другого подразделения, укажите его. '
                                  + ' '.join(source_status_warnings('[1]', results))}
                    return payload
        if condition and not (department != 'all' and len(results) == 1 and results[0].get('complete_condition')):
            payload['model_answer'] = {'status':'clarify', 'method':'rule', 'question':condition,
                                       'message':'Для выбора подходящего пункта требуется описание ситуации.'}
            return payload
        if not scoped and len(contract_subqueries(question)) > 1:
            payload['answer_warning'] = ('Вопрос содержит несколько видов договоров. Проверьте отдельный источник для каждого; '
                                         'одна найденная выдержка не является полным ответом.')
            generate = False
        groups = sorted({r['department'] for r in results if r.get('department')})
        if any(hit.get('candidate_only') for hit in results):
            generate = False
        if department == 'all' and joint_departments(question):
            # The user has already named both units. Only a scoped model response
            # can compare them; the first excerpt alone cannot answer this request.
            generate = False
        elif department == 'all' and len(groups) > 1 and not all(r.get('shared_assignment') for r in results):
            payload['clarification'] = {'question': 'К какому подразделению относится вопрос?',
                                        'options': [{'id': group, 'label': DEPARTMENT_LABELS[group]} for group in groups]}
            generate = generate and bool(results and results[0].get('scoped_hint'))
        if generate:
            answer, warning = generate_answer(question.strip(), results)
            if answer:
                # Only the final [1] is our source marker; the verbatim
                # document text may itself contain other bracketed numbers.
                if not results or not answer.endswith(' [1]'):
                    warning = 'Выдержка скрыта: некорректная ссылка на источник. Проверьте найденные источники.'
                else:
                    first = results[0]
                    if department == 'all' and first.get('explicit_assignment'):
                        answer = 'По регламенту «' + (first.get('title') or first['name']) + '». ' + answer
                    payload['answer'] = answer
                    exact = first.get('literal_excerpt')
                    for index, citation in enumerate(first.get('citations', []), 1):
                        if exact == citation['quote']:
                            payload['answer_reference'] = {'point':citation['number'], 'citation_index':index, 'source':1}
                            break
                    status_warnings = source_status_warnings('[1]', results)
                    if status_warnings:
                        warning = 'Проверьте актуальность: ' + '; '.join(status_warnings) + '. Статус и даты указаны вручную.'
            if warning:
                payload['answer_warning'] = warning
        return payload

    def do_PATCH(self):
        if not self.allowed_request():
            return self.error_json(403, 'Запрос с другого сайта запрещён.')
        match = re.fullmatch(r'/api/documents/([0-9a-f]{32})', urlsplit(self.path).path)
        if not match:
            return self.error_json(404, 'Документ не найден.')
        try:
            allowed = permitted_hashes()
            if not self.headers.get('Content-Type', '').lower().startswith('application/json'):
                raise ValueError('Некорректный формат запроса.')
            payload = json.loads(self.read_body(32 * 1024))
            required = {'title', 'version', 'status', 'effective_from', 'owner', 'source_url'}
            if not isinstance(payload, dict) or not required <= set(payload) or set(payload) - (required | {'effective_until'}):
                raise ValueError('Передайте все сведения о документе.')
            with INDEX_LOCK:
                with connect() as db:
                    existing = db.execute('SELECT effective_until, content_sha256 FROM documents WHERE id=?', (match.group(1),)).fetchone()
                    if not existing or (allowed is not None and existing['content_sha256'] not in allowed):
                        return self.error_json(404, 'Документ не найден.')
                    # Older clients know nothing about effective_until: preserve it.
                    payload.setdefault('effective_until', existing['effective_until'])
                    meta = validate_metadata(payload)
                    db.execute('UPDATE documents SET title=?, version=?, status=?, effective_from=?, effective_until=?, owner=?, source_url=? WHERE id=?',
                               (meta['title'], meta['version'], meta['status'], meta['effective_from'], meta['effective_until'], meta['owner'], meta['source_url'], match.group(1)))
                    row = db.execute('SELECT id, name, created_at, title, version, status, effective_from, effective_until, owner, source_url, original IS NOT NULL AS original_available FROM documents WHERE id=?', (match.group(1),)).fetchone()
                clear_search_cache()
            self.json_response(200, {'document': dict(row)})
        except CorpusConfigurationError as exc:
            self.error_json(503, str(exc))
        except (ValueError, UnicodeError):
            self.error_json(400, 'Не удалось сохранить сведения. Проверьте статус, дату и ссылку.')
        except Exception:
            self.error_json(500, 'Не удалось сохранить сведения о документе.')

    def do_DELETE(self):
        if not self.allowed_request():
            return self.error_json(403, 'Запрос с другого сайта запрещён.')
        path = urlsplit(self.path).path
        match = re.fullmatch(r'/api/documents/([0-9a-f]{32})', path)
        if not match:
            return self.error_json(404, 'Документ не найден.')
        try:
            allowed = permitted_hashes()
        except CorpusConfigurationError as exc:
            return self.error_json(503, str(exc))
        with INDEX_LOCK:
            with connect() as db:
                if allowed is None:
                    cursor = db.execute('DELETE FROM documents WHERE id = ?', (match.group(1),))
                else:
                    cursor = db.execute('DELETE FROM documents WHERE id = ? AND content_sha256 IN (?,?,?,?)', (match.group(1), *sorted(allowed)))
            if not cursor.rowcount:
                return self.error_json(404, 'Документ не найден.')
            clear_search_cache()
        self.json_response(200, {'ok': True})


if __name__ == '__main__':
    init_db()
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
        print(f'Ассистент запущен: http://{HOST}:{PORT}', flush=True)
        print('Остановить: Ctrl+C', flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nРабота завершена.')
    except OSError as exc:
        print(f'Не удалось запустить сервер: {exc}', file=sys.stderr)
        sys.exit(1)
