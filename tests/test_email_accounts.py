import re
from unittest.mock import patch
from urllib.parse import urlsplit

from tests.base import CogniCookTestCase, User, db


class TestEmailAccounts(CogniCookTestCase):
    password = "Saffron rivers and moonlit kitchens 927"
    new_password = "Cinnamon gardens under autumn skies 583"

    def setUp(self):
        super().setUp()
        self.config_patch = patch.dict(
            self.app.config,
            {
                "PUBLIC_BASE_URL": "https://cognicook.example",
                "ACCOUNT_TOKEN_TTL_SECONDS": 900,
                "AUTH_REGISTER_RATE_LIMIT_MAX_ATTEMPTS": 20,
            },
        )
        self.config_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.mail_patch = patch("services.account_email.send_account_email")
        self.mail = self.mail_patch.start()
        self.addCleanup(self.mail_patch.stop)

    def csrf_for(self, client, path):
        client.get(path)
        with client.session_transaction() as session:
            return session["_csrf_token"]

    def submit_registration(self, username="new_cook", email="new@example.test", client=None):
        client = client or self.client
        token = self.csrf_for(client, "/register")
        return client.post(
            "/register",
            data={
                "username": username,
                "email": email,
                "password": self.password,
                "confirm_password": self.password,
                "csrf_token": token,
            },
        )

    def emailed_path(self, prefix):
        for call in reversed(self.mail.call_args_list):
            body = call.kwargs.get("body", call.args[2] if len(call.args) > 2 else "")
            for candidate in re.findall(r'https?://[^\s<>"\']+', body):
                parsed = urlsplit(candidate)
                if parsed.path.startswith(prefix):
                    return parsed.path
        self.fail("Expected account email link was not sent")

    def request_recovery(self, email, client=None):
        client = client or self.client
        token = self.csrf_for(client, "/account/recovery")
        return client.post(
            "/account/recovery", data={"email": email, "csrf_token": token}
        )

    def reset_password(self, path, password=None, client=None):
        client = client or self.client
        password = password or self.new_password
        token = self.csrf_for(client, path)
        return client.post(
            path,
            data={
                "new_password": password,
                "confirm_password": password,
                "csrf_token": token,
            },
        )

    def test_registration_waits_for_posted_email_verification_before_creating_user(self):
        response = self.submit_registration()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/login")
        self.assertEqual(self.client.get("/favorites").status_code, 302)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0)

        verify_path = self.emailed_path("/account/verify/")
        csrf = self.csrf_for(self.client, verify_path)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0, "GET must not activate an email link")

        response = self.client.post(verify_path, data={"csrf_token": csrf})

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            user = User.query.filter_by(email="new@example.test").one()
            self.assertEqual(user.name, "new_cook")
            self.assertTrue(user.check_password(self.password))

    def test_existing_and_new_email_registration_have_identical_public_outcomes(self):
        self.create_user(username="existing_cook", email="existing@example.test", password=self.password)
        new_client = self.app.test_client()
        existing_client = self.app.test_client()

        new_response = self.submit_registration("new_cook", "new@example.test", new_client)
        existing_response = self.submit_registration("different_cook", "existing@example.test", existing_client)

        self.assertEqual(new_response.status_code, 302)
        self.assertEqual(existing_response.status_code, new_response.status_code)
        self.assertEqual(existing_response.headers["Location"], new_response.headers["Location"])
        with new_client.session_transaction() as session:
            new_messages = session.get("_flashes", [])
        with existing_client.session_transaction() as session:
            existing_messages = session.get("_flashes", [])
        self.assertEqual(existing_messages, new_messages)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)

    def test_registration_rejects_a_passphrase_shorter_than_fifteen_characters(self):
        with patch.object(self, "password", "Saffron sky 93"):
            response = self.submit_registration()

        self.assertIn(response.status_code, (200, 400))
        self.assertEqual(self.mail.call_count, 0)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0)

    def test_verification_link_is_single_use(self):
        self.submit_registration()
        path = self.emailed_path("/account/verify/")
        token = self.csrf_for(self.client, path)
        self.assertEqual(self.client.post(path, data={"csrf_token": token}).status_code, 302)

        token = self.csrf_for(self.client, "/login")
        response = self.client.post(path, data={"csrf_token": token})

        self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)

    def test_verification_link_expires(self):
        with patch.dict(self.app.config, {"ACCOUNT_TOKEN_TTL_SECONDS": 1}):
            with patch("services.account_email.time", return_value=1000):
                self.submit_registration()
            path = self.emailed_path("/account/verify/")
            token = self.csrf_for(self.client, "/login")
            with patch("services.account_email.time", return_value=1002):
                response = self.client.post(path, data={"csrf_token": token})

        self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0)

    def test_pending_registration_cannot_overwrite_an_account_created_in_the_meantime(self):
        self.submit_registration()
        path = self.emailed_path("/account/verify/")
        original_id = self.create_user(username="existing_cook", email="new@example.test", password=self.new_password)

        token = self.csrf_for(self.client, path)
        self.client.post(path, data={"csrf_token": token})

        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)
            user = db.session.get(User, original_id)
            self.assertEqual(user.name, "existing_cook")
            self.assertTrue(user.check_password(self.new_password))
            self.assertFalse(user.check_password(self.password))

    def test_recovery_does_not_disclose_whether_email_exists(self):
        user_id = self.create_user(email="existing@example.test", password=self.password)
        existing_client = self.app.test_client()
        missing_client = self.app.test_client()

        existing_response = self.request_recovery("existing@example.test", existing_client)
        self.assertTrue(self.emailed_path("/account/reset/"))
        self.mail.reset_mock()
        missing_response = self.request_recovery("missing@example.test", missing_client)

        self.assertEqual(existing_response.status_code, missing_response.status_code)
        self.assertEqual(existing_response.headers.get("Location"), missing_response.headers.get("Location"))
        with existing_client.session_transaction() as session:
            existing_messages = session.get("_flashes", [])
        with missing_client.session_transaction() as session:
            missing_messages = session.get("_flashes", [])
        self.assertEqual(existing_messages, missing_messages)
        missing_path = self.emailed_path("/account/reset/")
        response = self.reset_password(missing_path, client=missing_client)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(missing_client.get("/favorites").status_code, 302)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)
            self.assertTrue(db.session.get(User, user_id).check_password(self.password))

    def test_password_reset_is_single_use_and_revokes_preexisting_sessions(self):
        user_id = self.create_user(email="existing@example.test", password=self.password)
        self.login_user(password=self.password)
        self.assertEqual(self.client.get("/favorites").status_code, 200)
        cookie_name = self.app.config["SESSION_COOKIE_NAME"]
        old_cookie = self.client.get_cookie(cookie_name).value
        recovery_client = self.app.test_client()
        self.request_recovery("existing@example.test", recovery_client)
        path = self.emailed_path("/account/reset/")

        response = self.reset_password(path, client=recovery_client)

        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            user = db.session.get(User, user_id)
            self.assertTrue(user.check_password(self.new_password))
            self.assertFalse(user.check_password(self.password))
        self.client.set_cookie(cookie_name, old_cookie)
        self.assertEqual(self.client.get("/favorites").status_code, 302)
        token = self.csrf_for(recovery_client, "/login")
        replay = recovery_client.post(
            path,
            data={"new_password": self.password, "confirm_password": self.password, "csrf_token": token},
        )
        self.assertEqual(replay.status_code, 400)
        with self.app.app_context():
            self.assertTrue(db.session.get(User, user_id).check_password(self.new_password))

    def test_expired_reset_link_does_not_change_password(self):
        user_id = self.create_user(email="existing@example.test", password=self.password)
        with patch.dict(self.app.config, {"ACCOUNT_TOKEN_TTL_SECONDS": 1}):
            with patch("services.account_email.time", return_value=1000):
                self.request_recovery("existing@example.test")
            path = self.emailed_path("/account/reset/")
            token = self.csrf_for(self.client, "/login")
            with patch("services.account_email.time", return_value=1002):
                response = self.client.post(
                    path,
                    data={"new_password": self.new_password, "confirm_password": self.new_password, "csrf_token": token},
                )

        self.assertEqual(response.status_code, 400)
        with self.app.app_context():
            self.assertTrue(db.session.get(User, user_id).check_password(self.password))

    def test_password_reset_requires_csrf_and_matching_confirmation(self):
        user_id = self.create_user(email="existing@example.test", password=self.password)
        self.request_recovery("existing@example.test")
        path = self.emailed_path("/account/reset/")
        response = self.client.post(path, data={"new_password": self.new_password, "confirm_password": self.new_password})
        self.assertEqual(response.status_code, 400)

        token = self.csrf_for(self.client, path)
        response = self.client.post(
            path,
            data={"new_password": self.new_password, "confirm_password": "mismatched confirmation", "csrf_token": token},
        )
        self.assertIn(response.status_code, (200, 400))
        with self.app.app_context():
            self.assertTrue(db.session.get(User, user_id).check_password(self.password))

    def test_successful_registration_requests_are_limited_per_ip(self):
        for index in range(20):
            client = self.app.test_client()
            response = self.submit_registration(f"cook_{index}", f"cook{index}@example.test", client)
            self.assertEqual(response.status_code, 302)

        response = self.submit_registration("cook_20", "cook20@example.test", self.app.test_client())

        self.assertEqual(response.status_code, 429)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0)
