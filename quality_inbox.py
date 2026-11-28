"""Read candidate quality-service replies without trusting or publishing them."""
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
import hashlib
import imaplib
import os
import re
import ssl

MAX_MESSAGE_BYTES = 256 * 1024
MAX_CANDIDATES = 20


class InboxConfigurationError(ValueError):
    pass


class InboxError(Exception):
    pass


@dataclass(frozen=True)
class InboxConfig:
    host: str
    port: int
    username: str
    password: str
    mailbox: str

    @classmethod
    def from_environment(cls, prefix='QUALITY'):
        host = os.environ.get(prefix + '_IMAP_HOST', '').strip()
        username = os.environ.get(prefix + '_IMAP_USERNAME', '').strip()
        password = os.environ.get(prefix + '_IMAP_PASSWORD', '')
        mailbox = os.environ.get(prefix + '_IMAP_MAILBOX', 'INBOX').strip()
        try:
            port = int(os.environ.get(prefix + '_IMAP_PORT', '993'))
        except ValueError:
            raise InboxConfigurationError('Некорректный порт входящей почты.') from None
        if (not re.fullmatch(r'[A-Za-z0-9.-]{1,253}', host) or not 1 <= port <= 65535 or
                not username or not password or not re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', mailbox)):
            raise InboxConfigurationError('Входящая почта не настроена.')
        return cls(host, port, username, password, mailbox)


def parse_candidate(raw, request_id):
    """Return unverified plain text, or None; email headers are forgeable."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_MESSAGE_BYTES:
        return None
    if not re.fullmatch(r'[0-9a-f]{32}', request_id):
        raise ValueError('Некорректный номер обращения.')
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        subjects = msg.get_all('Subject', [])
        if len(subjects) != 1:
            return None
        ids = re.findall(r'(?<![A-Za-z0-9])Q-([0-9a-f]{32})(?![A-Za-z0-9])', str(subjects[0]), re.IGNORECASE)
        if not ids or {item.lower() for item in ids} != {request_id}:
            return None
        expected = f'<q-{request_id}@quality-assistant.invalid>'
        references = ' '.join(str(x) for key in ('In-Reply-To', 'References') for x in msg.get_all(key, []))
        if expected not in references.lower().split():
            return None
        if str(msg.get('Auto-Submitted', 'no')).strip().lower() != 'no':
            return None
        part = msg.get_body(preferencelist=('plain',))
        if part is None or part.get_content_disposition() == 'attachment':
            return None
        content = part.get_content()
        if not isinstance(content, str) or not content.strip() or len(content) > 100000 or '\x00' in content:
            return None
        return {'digest': hashlib.sha256(raw).hexdigest(), 'body': content.strip()}
    except (LookupError, ValueError, TypeError, UnicodeError):
        return None


def fetch_candidates(config, request_id):
    """Fetch bounded candidate replies in read-only mode without changing flags."""
    if not re.fullmatch(r'[0-9a-f]{32}', request_id):
        raise ValueError('Некорректный номер обращения.')
    conn = None
    try:
        conn = imaplib.IMAP4_SSL(config.host, config.port, ssl_context=ssl.create_default_context(), timeout=15)
        conn.login(config.username, config.password)
        status, _ = conn.select(config.mailbox, readonly=True)
        if status != 'OK':
            raise InboxError('Не удалось открыть входящую почту.')
        status, rows = conn.uid('search', None, 'SUBJECT', f'"Q-{request_id}"')
        if status != 'OK' or len(rows) != 1 or not isinstance(rows[0], bytes):
            raise InboxError('Не удалось найти ответы в почте.')
        identifiers = rows[0].split()
        if any(not re.fullmatch(rb'[0-9]+', uid) for uid in identifiers):
            raise InboxError('Некорректный ответ почтового сервера.')
        truncated = len(identifiers) > MAX_CANDIDATES
        candidates = []
        for uid in identifiers[-MAX_CANDIDATES:]:
            status, data = conn.uid('fetch', uid.decode('ascii'), f'(BODY.PEEK[]<0.{MAX_MESSAGE_BYTES + 1}>)')
            if status != 'OK':
                raise InboxError('Не удалось прочитать ответ из почты.')
            blocks = [item[1] for item in data if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], bytes)]
            if len(blocks) != 1:
                raise InboxError('Некорректный ответ почтового сервера.')
            parsed = parse_candidate(blocks[0], request_id)
            if parsed:
                candidates.append(parsed)
        return candidates, truncated
    except (OSError, imaplib.IMAP4.error, ssl.SSLError):
        raise InboxError('Не удалось подключиться к входящей почте.') from None
    finally:
        if conn is not None:
            try:
                conn.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
