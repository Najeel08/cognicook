from unittest.mock import patch

from tests.base import CogniCookTestCase, User, db


class TestRegistration(CogniCookTestCase):
    password = "R8!mK2za"
    new_password = "C5!mK8za"

    def test_blocked_registration_does_not_consume_another_identity_quota(self):
        from models.auth_quota import AuthQuota

        with patch.dict(self.app.config, {"AUTH_REGISTER_RATE_LIMIT_MAX_ATTEMPTS": 1}):
            with patch("app.time", return_value=6000):
                self.assertEqual(self.submit_registration().status_code, 302)
                response = self.submit_registration("second_cook", "second@example.test", self.app.test_client())
            self.assertEqual(response.status_code, 429)
        with self.app.app_context():
            self.assertEqual(AuthQuota.query.count(), 2)

    def test_session_insert_failure_rolls_back_registration(self):
        with self.app.app_context():
            db.session.execute(db.text(
                "CREATE TRIGGER reject_session BEFORE INSERT ON login_session "
                "BEGIN SELECT RAISE(ABORT, 'registration session failure'); END"
            ))
            db.session.commit()
        response = self.submit_registration()
        self.assertEqual(response.status_code, 500)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 0)

    def submit_registration(self, username="new_cook", email="new@example.test", client=None):
        client = client or self.client
        client.get("/register")
        with client.session_transaction() as session:
            token = session["_csrf_token"]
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

    def test_registration_creates_and_signs_in_account_immediately(self):
        response = self.submit_registration()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/dashboard")
        self.assertEqual(self.client.get("/favorites").status_code, 200)
        with self.app.app_context():
            user = User.query.filter_by(email="new@example.test").one()
            self.assertEqual(user.name, "new_cook")
            self.assertTrue(user.check_password(self.password))

    def test_duplicate_registration_preserves_existing_credentials(self):
        user_id = self.create_user(
            username="existing_cook", email="new@example.test", password=self.new_password,
        )

        response = self.submit_registration()

        self.assertIn(b"That username or email is already in use.", response.data)
        self.assertEqual(self.client.get("/favorites").status_code, 302)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 1)
            user = db.session.get(User, user_id)
            self.assertEqual(user.name, "existing_cook")
            self.assertTrue(user.check_password(self.new_password))

    def test_retired_email_routes_are_unavailable(self):
        token = self.get_csrf_token("/login")
        for path in ("/account/verify/retired-test-link", "/account/recovery", "/account/reset/retired-test-link"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 404)
                self.assertEqual(self.client.post(path, data={"csrf_token": token}).status_code, 404)
        self.assertNotIn(b"Forgot your password?", self.client.get("/login").data)

    def test_successful_registration_requests_are_limited_per_ip(self):
        with patch("app.time", return_value=6000):
            for index in range(20):
                client = self.app.test_client()
                response = self.submit_registration(f"cook_{index}", f"cook{index}@example.test", client)
                self.assertEqual(response.status_code, 302)

            response = self.submit_registration("cook_20", "cook20@example.test", self.app.test_client())

        self.assertEqual(response.status_code, 429)
        with self.app.app_context():
            self.assertEqual(User.query.count(), 20)
