from time import time
from unittest.mock import patch

from flask_login.utils import encode_cookie

from models.login_session import LoginSession, session_digest
from tests.base import CogniCookTestCase, User, db


class TestAuthSessions(CogniCookTestCase):
    original_password = "river meadow lantern velvet"
    replacement_password = "R7!mK2za"

    def setUp(self):
        super().setUp()
        self.user_id = self.create_user(password=self.original_password)

    def csrf_for(self, client, path="/login"):
        client.get(path)
        with client.session_transaction() as session:
            return session["_csrf_token"]

    def authenticate(self, client):
        response = client.post(
            "/login",
            data={
                "username": "tester_user",
                "password": self.original_password,
                "csrf_token": self.csrf_for(client),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.get("/favorites").status_code, 200)

    def change_password(self, **changes):
        fields = {
            "current_password": self.original_password,
            "new_password": self.replacement_password,
            "confirm_password": self.replacement_password,
            "csrf_token": self.csrf_for(self.client, "/account/password"),
        }
        fields.update(changes)
        return self.client.post("/account/password", data=fields)

    def assert_credentials_not_logged(self, output):
        text = "\n".join(output)
        sensitive_values = (
            self.original_password,
            self.replacement_password,
            "incorrect credential marker",
            "tester@example.com",
        )
        self.assertTrue(
            all(value not in text for value in sensitive_values),
            "Authentication logs must omit submitted credentials and email addresses.",
        )

    def test_logout_rejects_replay_of_the_previous_cookie(self):
        self.authenticate(self.client)
        cookie_name = self.app.config["SESSION_COOKIE_NAME"]
        old_cookie = self.client.get_cookie(cookie_name).value
        remember_cookie = self.app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
        with self.app.app_context():
            self.client.set_cookie(remember_cookie, encode_cookie(str(self.user_id)))

        response = self.client.post(
            "/logout",
            data={"csrf_token": self.csrf_for(self.client, "/dashboard")},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(self.client.get_cookie(remember_cookie))
        self.assertEqual(self.client.get("/favorites").status_code, 302)

        self.client.set_cookie(cookie_name, old_cookie)
        replay_response = self.client.get("/favorites")
        self.assertEqual(replay_response.status_code, 302)
        self.assertIn("/login", replay_response.headers["Location"])

    def test_login_rejects_a_credential_that_changed_before_session_creation(self):
        security_tools = self.app.extensions["security_tools"]
        clear_failures = security_tools["clear_auth_failures"]

        def change_credential_before_login_commit(key):
            clear_failures(key)
            db.session.execute(db.update(User).where(User.id == self.user_id).values(
                password_hash="synthetic-changed-credential",
            ))

        with patch.dict(security_tools, {"clear_auth_failures": change_credential_before_login_commit}):
            response = self.login_user(password=self.original_password)

        self.assertIn(b"Invalid username or password", response.data)
        self.assertEqual(self.client.get("/account").status_code, 302)
        with self.app.app_context():
            self.assertEqual(LoginSession.query.filter_by(user_id=self.user_id).count(), 0)

    def test_login_limit_includes_an_in_progress_password_check(self):
        tools = self.app.extensions["security_tools"]
        with patch.dict(self.app.config, {"AUTH_ACCOUNT_LOCKOUT_MAX_ATTEMPTS": 1}):
            with self.app.test_request_context("/login", method="POST"):
                self.assertFalse(tools["is_auth_rate_limited"]("tester_user"))
            with self.app.test_request_context(
                "/login", method="POST", environ_overrides={"REMOTE_ADDR": "192.0.2.2"}
            ):
                self.assertTrue(tools["is_auth_rate_limited"]("tester_user"))

    def test_successful_login_preserves_other_accounts_ip_failures(self):
        from models.auth_attempt import AuthAttempt

        self.login_user(username="other_cook", password="incorrect")
        self.authenticate(self.client)
        with self.app.app_context():
            self.assertEqual(AuthAttempt.query.filter_by(key="login:127.0.0.1").count(), 1)
            self.assertEqual(AuthAttempt.query.count(), 2)

    def test_signed_cookie_without_a_server_login_token_is_rejected(self):
        self.authenticate(self.client)
        with self.client.session_transaction() as session:
            forged_session = {
                "_user_id": str(self.user_id),
                "_id": session["_id"],
                "_fresh": True,
                "_permanent": True,
            }

        serializer = self.app.session_interface.get_signing_serializer(self.app)
        self.client.set_cookie(
            self.app.config["SESSION_COOKIE_NAME"], serializer.dumps(forged_session)
        )
        response = self.client.get("/favorites")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_expired_server_login_session_is_rejected(self):
        self.authenticate(self.client)
        with self.client.session_transaction() as session:
            token_hash = session_digest(session["login_token"])
        with self.app.app_context():
            login_session = db.session.get(LoginSession, token_hash)
            self.assertIsNotNone(login_session)
            login_session.expires_at = time() - 1
            db.session.commit()

        response = self.client.get("/favorites")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_password_credential_change_invalidates_an_issued_login_session(self):
        self.authenticate(self.client)
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            user.set_password(self.replacement_password)
            db.session.commit()

        response = self.client.get("/favorites")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_successful_login_emits_a_safe_authentication_event(self):
        with self.assertLogs(self.app.logger, level="INFO") as events:
            self.authenticate(self.client)

        text = "\n".join(events.output)
        self.assertIn("security_event=login_success", text)
        self.assertIn("endpoint=login", text)
        self.assert_credentials_not_logged(events.output)

    def test_failed_login_emits_a_safe_authentication_event(self):
        token = self.csrf_for(self.client)
        with self.assertLogs(self.app.logger, level="INFO") as events:
            response = self.client.post(
                "/login",
                data={
                    "username": "tester_user",
                    "password": "incorrect credential marker",
                    "csrf_token": token,
                },
            )

        self.assertEqual(response.status_code, 200)
        text = "\n".join(events.output)
        self.assertIn("security_event=login_failure", text)
        self.assertIn("endpoint=login", text)
        self.assert_credentials_not_logged(events.output)

    def test_logout_emits_a_safe_authentication_event(self):
        self.authenticate(self.client)
        token = self.csrf_for(self.client, "/dashboard")
        with self.assertLogs(self.app.logger, level="INFO") as events:
            response = self.client.post("/logout", data={"csrf_token": token})

        self.assertEqual(response.status_code, 302)
        text = "\n".join(events.output)
        self.assertIn("security_event=logout", text)
        self.assertIn("endpoint=logout", text)
        self.assert_credentials_not_logged(events.output)

    def test_password_change_requires_login(self):
        response = self.client.get("/account/password")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_password_change_rejects_an_incorrect_current_password(self):
        self.authenticate(self.client)
        response = self.change_password(current_password="incorrect credential marker")

        self.assertIn(response.status_code, (200, 400))
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(user.check_password(self.original_password))
            self.assertFalse(user.check_password(self.replacement_password))
        self.assertEqual(self.client.get("/favorites").status_code, 200)

    def test_password_change_rejects_mismatched_confirmation(self):
        self.authenticate(self.client)
        response = self.change_password(confirm_password="a different long passphrase")

        self.assertIn(response.status_code, (200, 400))
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(user.check_password(self.original_password))
            self.assertFalse(user.check_password(self.replacement_password))

    def test_password_change_accepts_an_eight_character_password(self):
        self.authenticate(self.client)
        response = self.change_password()

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(user.check_password(self.replacement_password))
            self.assertFalse(user.check_password(self.original_password))

    def test_password_change_invalidates_current_and_other_sessions(self):
        other_client = self.app.test_client()
        self.authenticate(self.client)
        self.authenticate(other_client)
        cookie_name = self.app.config["SESSION_COOKIE_NAME"]
        old_cookies = [
            (client, client.get_cookie(cookie_name).value)
            for client in (self.client, other_client)
        ]

        response = self.change_password()
        self.assertEqual(response.status_code, 302)
        for client, old_cookie in old_cookies:
            with self.subTest(client="current" if client is self.client else "other"):
                self.assertEqual(client.get("/favorites").status_code, 302)
                client.set_cookie(cookie_name, old_cookie)
                self.assertEqual(client.get("/favorites").status_code, 302)
