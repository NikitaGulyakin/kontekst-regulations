#!/usr/bin/env python3
"""Local-only prototype for searching corporate documents."""
import json
import mimetypes
import os
from pathlib import Path
import sqlite3
import sys
from datetime import datetime, timezone
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit
from uuid import uuid4

from retrieval import extract_text, search

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / 'static'
DB_PATH = ROOT / 'data' / 'documents.sqlite3'
MAX_UPLOAD = 10 * 1024 * 1024
MAX_BODY = MAX_UPLOAD + 128 * 1024
HOST = '127.0.0.1'
PORT = int(os.environ.get('ASSISTANT_PORT', '8765'))


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    with connect() as db:
        db.execute('CREATE TABLE IF NOT EXISTS documents (id TEXT PRIMARY KEY, name TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL)')


class Handler(BaseHTTPRequestHandler):
    server_version = 'LocalAssistant/0.1'

    def log_message(self, fmt, *args):
        # Avoid logging document names, questions or content.
        pass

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

    def allowed_origin(self):
        origin = self.headers.get('Origin')
        return not origin or origin in (f'http://127.0.0.1:{PORT}', f'http://localhost:{PORT}')

    def read_body(self, max_size):
        try:
            length = int(self.headers.get('Content-Length', '-1'))
        except ValueError:
            raise ValueError('Некорректный размер запроса.')
        if length < 0 or length > max_size:
            raise ValueError('Запрос слишком большой или его размер не указан.')
        return self.rfile.read(length)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/api/documents':
            with connect() as db:
                rows = db.execute('SELECT id, name, created_at FROM documents ORDER BY created_at DESC').fetchall()
            return self.json_response(200, {'documents': [dict(row) for row in rows]})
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

    def do_POST(self):
        if not self.allowed_origin():
            return self.error_json(403, 'Запрос с другого сайта запрещён.')
        path = urlsplit(self.path).path
        try:
            if path == '/api/documents':
                self.upload()
            elif path == '/api/search':
                self.search_documents()
            else:
                self.error_json(404, 'Не найдено.')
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
        parts = [p for p in msg.iter_parts() if p.get_param('name', header='content-disposition') == 'file']
        if len(parts) != 1:
            raise ValueError('Загрузите один файл.')
        part = parts[0]
        name = (part.get_filename() or '').replace('\\', '/').split('/')[-1].strip()
        if not name or len(name) > 255 or Path(name).suffix.lower() not in ('.txt', '.md', '.docx'):
            raise ValueError('Поддерживаются файлы TXT, MD и DOCX.')
        data = part.get_payload(decode=True) or b''
        if len(data) > MAX_UPLOAD:
            raise ValueError('Максимальный размер файла — 10 МБ.')
        text = extract_text(name, data).strip()
        if not text:
            raise ValueError('В файле не найден текст.')
        doc = {'id': uuid4().hex, 'name': name, 'created_at': datetime.now(timezone.utc).isoformat()}
        with connect() as db:
            db.execute('INSERT INTO documents (id, name, text, created_at) VALUES (?, ?, ?, ?)', (doc['id'], name, text, doc['created_at']))
        self.json_response(201, {'document': doc})

    def search_documents(self):
        body = self.read_body(32 * 1024)
        try:
            obj = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ValueError('Некорректный запрос.')
        question = obj.get('question') if isinstance(obj, dict) else None
        if not isinstance(question, str) or not question.strip() or len(question) > 2000:
            raise ValueError('Введите вопрос длиной до 2000 символов.')
        with connect() as db:
            docs = [dict(row) for row in db.execute('SELECT id, name, text FROM documents')]
        self.json_response(200, {'results': search(question.strip(), docs)})

    def do_DELETE(self):
        if not self.allowed_origin():
            return self.error_json(403, 'Запрос с другого сайта запрещён.')
        path = urlsplit(self.path).path
        prefix = '/api/documents/'
        doc_id = path[len(prefix):] if path.startswith(prefix) else ''
        if len(doc_id) != 32 or any(c not in '0123456789abcdef' for c in doc_id):
            return self.error_json(404, 'Документ не найден.')
        with connect() as db:
            cursor = db.execute('DELETE FROM documents WHERE id = ?', (doc_id,))
        if not cursor.rowcount:
            return self.error_json(404, 'Документ не найден.')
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
