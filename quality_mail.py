"""SMTP transport for explicitly submitted quality-service questions.

No connection is made on import. Delivery to the final mailbox is not guaranteed
by SMTP acceptance; callers must distinguish it from a recipient's reply.
"""
from __future__ import annotations
from dataclasses import dataclass
from email.message import EmailMessage
import os
import re
import smtplib
import ssl

_MAIL = re.compile(r'^[A-Za-z0-9.!#$%&\'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$', re.ASCII)
_REQUEST = re.compile(r'^[A-Za-z0-9-]{4,64}$')


class MailConfigurationError(ValueError):
    pass


@dataclass(frozen=True)
class MailConfig:
    host: str
    port: int
    mode: str
    username: str
    password: str
    sender: str
    recipient: str

    @classmethod
    def from_environment(cls, prefix='QUALITY', recipient_required=True):
        host = os.environ.get(prefix + '_SMTP_HOST', '').strip()
        mode = os.environ.get(prefix + '_SMTP_MODE', 'starttls').strip().lower()
        username = os.environ.get(prefix + '_SMTP_USERNAME', '').strip()
        password = os.environ.get(prefix + '_SMTP_PASSWORD', '')
        sender = os.environ.get(prefix + '_MAIL_FROM', '').strip()
        recipient = os.environ.get(prefix + '_MAIL_TO', '').strip()
        try:
            port = int(os.environ.get(prefix + '_SMTP_PORT', '465' if mode == 'ssl' else '587'))
        except ValueError as exc:
            raise MailConfigurationError('Некорректный порт почтового сервера.') from exc
        if not host or len(host) > 253 or not re.fullmatch(r'[A-Za-z0-9.-]+', host):
            raise MailConfigurationError('Не настроен адрес почтового сервера.')
        if not 1 <= port <= 65535 or mode not in ('ssl', 'starttls'):
            raise MailConfigurationError('Нужно настроить защищённое подключение к почте.')
        if not username or not password:
            raise MailConfigurationError('Не настроены данные для входа в почту.')
        if not _MAIL.fullmatch(sender) or (recipient_required and not _MAIL.fullmatch(recipient)):
            raise MailConfigurationError('Не настроены адрес отправителя или службы качества.')
        return cls(host, port, mode, username, password, sender, recipient)


def compose_question(config: MailConfig, request_id: str, question: str, context: str = '') -> EmailMessage:
    if not isinstance(request_id, str) or not _REQUEST.fullmatch(request_id):
        raise ValueError('Некорректный номер обращения.')
    if not isinstance(question, str) or not question.strip() or len(question) > 4000:
        raise ValueError('Вопрос должен содержать от 1 до 4000 символов.')
    if not isinstance(context, str) or len(context) > 12000:
        raise ValueError('Контекст обращения слишком длинный.')
    msg = EmailMessage()
    msg['Subject'] = f'Вопрос по регламенту: обращение {request_id}'
    msg['From'] = config.sender
    msg['To'] = config.recipient
    msg['Reply-To'] = config.sender
    # Stable correlation identifier; it does not authenticate a reply.
    msg['Message-ID'] = f'<{request_id.lower()}@quality-assistant.invalid>'
    body = f'Обращение: {request_id}\n\nВопрос сотрудника:\n{question.strip()}\n'
    if context.strip():
        body += f'\nКонтекст:\n{context.strip()}\n'
    body += '\nОтветьте на это письмо, сохранив номер обращения в теме.\n'
    msg.set_content(body)
    return msg


def send_question(config: MailConfig, request_id: str, question: str, context: str = '') -> str:
    """Return accepted, rejected or uncertain. Never automatically retry.

    An interrupted send can have been accepted despite the missing response.
    The caller must not report rejection or retry automatically in that case.
    """
    message = compose_question(config, request_id, question, context)
    return deliver(config, message)


def deliver(config, message):
    submitted = False
    try:
        tls = ssl.create_default_context()
        if config.mode == 'ssl':
            client = smtplib.SMTP_SSL(config.host, config.port, timeout=15, context=tls)
        else:
            client = smtplib.SMTP(config.host, config.port, timeout=15)
        with client:
            if config.mode == 'starttls':
                client.ehlo()
                client.starttls(context=tls)
                client.ehlo()
            client.login(config.username, config.password)
            submitted = True
            refused = client.send_message(message)
            if refused:
                return 'rejected'
            return 'accepted'
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        return 'rejected'
    except (OSError, smtplib.SMTPException, ssl.SSLError):
        return 'uncertain' if submitted else 'rejected'
