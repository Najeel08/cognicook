import smtplib
import ssl
from unittest.mock import patch

from tests.base import CogniCookTestCase
from models.account_token import AccountToken
from services.account_email import send_account_email


class TestEmailTransport(CogniCookTestCase):
    def test_starttls_verifies_certificates_before_authenticating(self):
        with self.app.app_context(), patch.dict(self.app.config, {
            "SMTP_HOST": "smtp.example.test", "SMTP_FROM": "accounts@example.test",
            "SMTP_USERNAME": "test-user", "SMTP_PASSWORD": "synthetic-test-only",
            "SMTP_PORT": 587,
        }), patch("services.account_email.smtplib.SMTP") as smtp:
            send_account_email("recipient@example.test", "Test", "Synthetic message")
            client = smtp.return_value.__enter__.return_value
            context = client.starttls.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertEqual(smtp.call_args.kwargs["timeout"], 10)
            names = [call[0] for call in client.method_calls]
            self.assertLess(names.index("starttls"), names.index("login"))
            self.assertLess(names.index("login"), names.index("send_message"))

    def test_implicit_tls_also_verifies_server_certificates(self):
        with self.app.app_context(), patch.dict(self.app.config, {
            "SMTP_HOST": "smtp.example.test", "SMTP_FROM": "accounts@example.test",
            "SMTP_PORT": 465, "SMTP_USE_SSL": True,
        }), patch("services.account_email.smtplib.SMTP_SSL") as smtp:
            send_account_email("recipient@example.test", "Test", "Synthetic message")
            context = smtp.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            smtp.return_value.__enter__.return_value.starttls.assert_not_called()

    def test_delivery_failure_is_private_and_removes_the_pending_token(self):
        self.mail_capture.side_effect = smtplib.SMTPException("private-smtp-error-marker")
        with self.assertLogs(self.app.logger, level="ERROR") as captured:
            response = self.register_user(verify=False)
        self.assertIn(b"check your email", response.data)
        self.assertNotIn("private-smtp-error-marker", "\n".join(captured.output))
        with self.app.app_context():
            self.assertEqual(AccountToken.query.count(), 0)

    def test_email_link_origin_does_not_use_the_request_host(self):
        with patch.dict(self.app.config, {"PUBLIC_BASE_URL": "https://cognicook.example"}):
            self.register_user(verify=False)
        body = self.mail_capture.call_args.args[2]
        self.assertIn("https://cognicook.example/account/verify/", body)
        self.assertNotIn("http://localhost", body)
