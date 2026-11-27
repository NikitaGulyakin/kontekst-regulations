from email.message import EmailMessage
import imaplib
import os
import unittest
from unittest.mock import MagicMock, patch

from quality_inbox import (InboxConfig, InboxConfigurationError, InboxError,
                           MAX_MESSAGE_BYTES, fetch_candidates, parse_candidate)


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.request_id = 'a' * 32
        self.config = InboxConfig('imap.example.org', 993, 'user', 'secret', 'INBOX')

    def message(self, subject=None, reference=True, auto=None, text='Проверенный текст сотрудника.'):
        message = EmailMessage()
        message['From'] = 'quality@example.org'
        message['To'] = 'person@example.org'
        message['Subject'] = subject or 'Re: Вопрос Q-' + self.request_id
        if reference:
            message['In-Reply-To'] = f'<q-{self.request_id}@quality-assistant.invalid>'
        if auto:
            message['Auto-Submitted'] = auto
        message.set_content(text)
        return message.as_bytes()

    def client(self, raw):
        client = MagicMock()
        client.select.return_value = ('OK', [b'1'])
        client.uid.side_effect = [('OK', [b'4']), ('OK', [(b'4 (BODY[] {10}', raw), b')'])]
        return client

    def test_config_requires_tls_parameters_and_valid_folder(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(InboxConfigurationError):
            InboxConfig.from_environment()
        env = {'QUALITY_IMAP_HOST': 'imap.example.org', 'QUALITY_IMAP_USERNAME': 'user', 'QUALITY_IMAP_PASSWORD': 'secret'}
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(InboxConfig.from_environment().port, 993)
        for changes in ({'QUALITY_IMAP_PORT': '0'}, {'QUALITY_IMAP_HOST': 'https://evil'},
                        {'QUALITY_IMAP_MAILBOX': 'INBOX\r\nLOGOUT'}):
            with self.subTest(changes=changes), patch.dict(os.environ, {**env, **changes}, clear=True), self.assertRaises(InboxConfigurationError):
                InboxConfig.from_environment()

    def test_accepts_correlated_plain_text_but_marks_nothing_verified(self):
        candidate = parse_candidate(self.message(), self.request_id)
        self.assertEqual(candidate['body'], 'Проверенный текст сотрудника.')
        self.assertEqual(len(candidate['digest']), 64)
        self.assertNotIn('verified', candidate)

    def test_rejects_missing_or_ambiguous_correlation_and_auto_reply(self):
        for raw in (self.message(reference=False), self.message(subject='Не тот вопрос Q-' + 'b' * 32),
                    self.message(subject='Q-' + self.request_id + ' Q-' + 'b' * 32),
                    self.message(auto='auto-replied'), self.message(text='  ')):
            self.assertIsNone(parse_candidate(raw, self.request_id))

    def test_rejects_oversize_and_html_only(self):
        self.assertIsNone(parse_candidate(b'x' * (MAX_MESSAGE_BYTES + 1), self.request_id))
        msg = EmailMessage()
        msg['Subject'] = 'Re: Q-' + self.request_id
        msg['References'] = f'<q-{self.request_id}@quality-assistant.invalid>'
        msg.set_content('<p>Текст</p>', subtype='html')
        self.assertIsNone(parse_candidate(msg.as_bytes(), self.request_id))

    def test_uses_readonly_tls_and_peek(self):
        client = self.client(self.message())
        with patch('quality_inbox.imaplib.IMAP4_SSL', return_value=client) as constructor:
            items, truncated = fetch_candidates(self.config, self.request_id)
        self.assertEqual(len(items), 1)
        self.assertFalse(truncated)
        constructor.assert_called_once()
        self.assertIsNotNone(constructor.call_args.kwargs['ssl_context'])
        client.select.assert_called_once_with('INBOX', readonly=True)
        self.assertIn('BODY.PEEK', client.uid.call_args_list[1].args[2])
        client.logout.assert_called_once()

    def test_imap_failure_is_not_treated_as_empty_inbox(self):
        client = self.client(self.message())
        client.uid.side_effect = imaplib.IMAP4.error('failed')
        with patch('quality_inbox.imaplib.IMAP4_SSL', return_value=client), self.assertRaises(InboxError):
            fetch_candidates(self.config, self.request_id)
        client.logout.assert_called_once()

    def test_invalid_uid_is_rejected(self):
        client = self.client(self.message())
        client.uid.side_effect = [('OK', [b'4 5:*'])]
        with patch('quality_inbox.imaplib.IMAP4_SSL', return_value=client), self.assertRaises(InboxError):
            fetch_candidates(self.config, self.request_id)

    def test_large_candidate_list_is_bounded_and_reported(self):
        client = MagicMock()
        client.select.return_value = ('OK', [b'21'])
        client.uid.side_effect = [('OK', [b' '.join(str(i).encode() for i in range(21))])] + [('OK', [(b'body', self.message())])] * 20
        with patch('quality_inbox.imaplib.IMAP4_SSL', return_value=client):
            items, truncated = fetch_candidates(self.config, self.request_id)
        self.assertTrue(truncated)
        self.assertEqual(len(items), 20)


if __name__ == '__main__':
    unittest.main()
