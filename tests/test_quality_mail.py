import os
import smtplib
import unittest
from unittest.mock import MagicMock, patch
from quality_mail import MailConfig, MailConfigurationError, compose_question, send_question


class QualityMailTests(unittest.TestCase):
    def setUp(self):
        self.config = MailConfig('smtp.example.org', 587, 'starttls', 'user', 'secret', 'user@example.org', 'quality@example.org')

    def test_requires_explicit_configuration(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(MailConfigurationError):
            MailConfig.from_environment()

    def test_rejects_cleartext_or_header_injection(self):
        env = {'QUALITY_SMTP_HOST':'smtp.example.org', 'QUALITY_SMTP_MODE':'plain', 'QUALITY_SMTP_USERNAME':'a', 'QUALITY_SMTP_PASSWORD':'b', 'QUALITY_MAIL_FROM':'a@example.org', 'QUALITY_MAIL_TO':'q@example.org'}
        with patch.dict(os.environ, env, clear=True), self.assertRaises(MailConfigurationError):
            MailConfig.from_environment()
        with self.assertRaises(ValueError):
            compose_question(self.config, '123\nBcc: x', 'Вопрос')

    def test_message_has_question_and_request_id(self):
        msg = compose_question(self.config, 'Q-12345', 'Кто отвечает?', 'Подразделение ИБ')
        self.assertIn('Q-12345', str(msg['Subject']))
        self.assertIn('Кто отвечает?', msg.get_content())
        self.assertEqual(str(msg['To']), 'quality@example.org')
        self.assertEqual(str(msg['Message-ID']), '<q-12345@quality-assistant.invalid>')

    def test_starttls_login_and_accept(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.send_message.return_value = {}
        with patch('quality_mail.smtplib.SMTP', return_value=client):
            self.assertEqual(send_question(self.config, 'Q-12345', 'Вопрос'), 'accepted')
        client.starttls.assert_called_once()
        client.login.assert_called_once_with('user', 'secret')

    def test_disconnect_during_submission_is_uncertain(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.send_message.side_effect = smtplib.SMTPServerDisconnected('lost')
        with patch('quality_mail.smtplib.SMTP', return_value=client):
            self.assertEqual(send_question(self.config, 'Q-12345', 'Вопрос'), 'uncertain')

    def test_failure_before_submission_is_rejected(self):
        with patch('quality_mail.smtplib.SMTP', side_effect=OSError('no connection')):
            self.assertEqual(send_question(self.config, 'Q-12345', 'Вопрос'), 'rejected')

    def test_recipient_refusal_is_not_success(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.send_message.return_value = {'quality@example.org': (550, b'no')}
        with patch('quality_mail.smtplib.SMTP', return_value=client):
            self.assertEqual(send_question(self.config, 'Q-12345', 'Вопрос'), 'rejected')


if __name__ == '__main__':
    unittest.main()
