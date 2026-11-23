from hmac import new as hmac_new
from http.cookies import SimpleCookie
from time import time

from flask_login.utils import encode_cookie
from sqlalchemy import text

from tests.base import CogniCookTestCase, Favorite, Recipe, User, db
from models.auth_attempt import AuthAttempt
from models.auth_quota import AuthQuota
from models.login_session import LoginSession


class TestAccountDeletion(CogniCookTestCase):
    username = "tester_user"
    email = "tester@example.com"
    password = "river meadow lantern velvet"

    def setUp(self):
        self.assertEqual(self.app.config["SQLALCHEMY_DATABASE_URI"], "sqlite://")
        with self.app.app_context():
            self.assertIn(db.engine.url.database, (None, ":memory:"))
            databases = db.session.execute(text("PRAGMA database_list")).all()
            self.assertTrue(databases)
            self.assertTrue(all(row[2] == "" for row in databases))
            db.session.remove()
        super().setUp()
        self.user_id = self.create_user(password=self.password)

    def csrf_for(self, client, path="/login"):
        client.get(path)
        with client.session_transaction() as session:
            return session["_csrf_token"]

    def authenticate(self, client, username=None):
        response = client.post(
            "/login",
            data={
                "username": username or self.username,
                "password": self.password,
                "csrf_token": self.csrf_for(client),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.get("/favorites").status_code, 200)

    def delete_account(self, **changes):
        fields = {
            "current_password": self.password,
            "confirm_delete": "yes",
            "csrf_token": self.csrf_for(self.client),
        }
        fields.update(changes)
        return self.client.post("/account/delete", data=fields)

    def account_keys(self, user_id, username, email):
        identities = (
            ("login", username),
            ("register", email),
            ("recover_account", email),
            ("change_password", str(user_id)),
            ("delete_account", str(user_id)),
        )
        key = str(self.app.config["SECRET_KEY"]).encode("utf-8")
        return {
            f"{endpoint}:account:"
            + hmac_new(key, identity.strip().lower().encode("utf-8"), "sha256").hexdigest()
            for endpoint, identity in identities
        }

    def seed_related_records(self):
        self.other_user_id = self.create_user(
            username="other_member", email="other@example.com", password=self.password
        )
        self.authenticate(self.client)
        self.second_client = self.app.test_client()
        self.authenticate(self.second_client)
        self.other_client = self.app.test_client()
        self.authenticate(self.other_client, username="other_member")
        self.own_keys = self.account_keys(self.user_id, self.username, self.email)
        self.other_keys = self.account_keys(
            self.other_user_id, "other_member", "other@example.com"
        )
        self.shared_keys = {
            f"{endpoint}:127.0.0.1"
            for endpoint in (
                "login", "register", "recover_account", "change_password", "delete_account"
            )
        }
        now = time()
        with self.app.app_context():
            recipe_id = Recipe.query.order_by(Recipe.id).first().id
            db.session.add_all([
                Favorite(user_id=self.user_id, recipe_id=recipe_id),
                Favorite(user_id=self.other_user_id, recipe_id=recipe_id),
            ])
            for key in self.own_keys | self.other_keys | self.shared_keys:
                db.session.add(AuthAttempt(key=key, attempted_at=now))
                db.session.add(AuthQuota(key=key, window=int(now), count=1))
            db.session.commit()

    def database_snapshot(self):
        with self.app.app_context():
            return {
                model.__tablename__: sorted(
                    (tuple(row) for row in db.session.execute(model.__table__.select())),
                    key=repr,
                )
                for model in (User, Favorite, Recipe, LoginSession, AuthAttempt, AuthQuota)
            }

    def assert_account_exists(self):
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(User, self.user_id))

    def assert_account_form(self, response):
        self.assertIn(b'action="/account/delete"', response.data)
        self.assertIn(b'name="current_password"', response.data)
        self.assertIn(b'name="confirm_delete"', response.data)

    def test_account_requires_login(self):
        response = self.client.get("/account")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])

    def test_account_shows_current_profile_and_security_actions(self):
        self.authenticate(self.client)
        response = self.client.get("/account")
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.username.encode(), response.data)
        self.assertIn(self.email.encode(), response.data)
        self.assertIn(b'action="/account/password"', response.data)
        self.assert_account_form(response)

    def test_delete_requires_login(self):
        response = self.delete_account()
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        self.assert_account_exists()

    def test_delete_requires_csrf(self):
        self.authenticate(self.client)
        response = self.client.post(
            "/account/delete",
            data={"current_password": self.password, "confirm_delete": "yes"},
        )
        self.assertEqual(response.status_code, 400)
        self.assert_account_exists()

    def test_delete_rejects_get_requests(self):
        self.authenticate(self.client)
        response = self.client.get("/account/delete")
        self.assertEqual(response.status_code, 405)
        self.assert_account_exists()

    def test_deleted_user_cannot_log_in_again(self):
        self.authenticate(self.client)
        self.assertEqual(self.delete_account().status_code, 302)
        response = self.client.post(
            "/login",
            data={
                "username": self.username,
                "password": self.password,
                "csrf_token": self.csrf_for(self.client),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get("/favorites").status_code, 302)
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, self.user_id))

    def test_delete_rejects_incorrect_current_password(self):
        self.authenticate(self.client)
        response = self.delete_account(current_password="incorrect credential marker")
        self.assertEqual(response.status_code, 400)
        self.assert_account_form(response)
        self.assert_account_exists()
        self.assertEqual(self.client.get("/favorites").status_code, 200)

    def test_delete_requires_explicit_confirmation(self):
        self.authenticate(self.client)
        for confirmation in ("", "no"):
            with self.subTest(confirmation=confirmation):
                response = self.delete_account(confirm_delete=confirmation)
                self.assertEqual(response.status_code, 400)
                self.assert_account_form(response)
                self.assert_account_exists()

    def test_delete_rate_limits_after_five_failed_passwords(self):
        self.authenticate(self.client)
        for attempt in range(5):
            with self.subTest(attempt=attempt + 1):
                response = self.delete_account(current_password="incorrect credential marker")
                self.assertEqual(response.status_code, 400)
        response = self.delete_account(current_password="incorrect credential marker")
        self.assertEqual(response.status_code, 429)
        self.assert_account_exists()

    def test_delete_removes_only_authenticated_user_and_owned_records(self):
        self.seed_related_records()
        before = self.database_snapshot()
        response = self.delete_account(user_id=str(self.other_user_id))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/dashboard")
        with self.app.app_context():
            self.assertIsNone(db.session.get(User, self.user_id))
            self.assertIsNotNone(db.session.get(User, self.other_user_id))
            self.assertEqual(Favorite.query.filter_by(user_id=self.user_id).count(), 0)
            self.assertEqual(Favorite.query.filter_by(user_id=self.other_user_id).count(), 1)
            self.assertEqual(LoginSession.query.filter_by(user_id=self.user_id).count(), 0)
            self.assertEqual(LoginSession.query.filter_by(user_id=self.other_user_id).count(), 1)
            for model in (AuthAttempt, AuthQuota):
                remaining_keys = {row.key for row in model.query.all()}
                self.assertFalse(remaining_keys & self.own_keys)
                self.assertTrue((self.other_keys | self.shared_keys) <= remaining_keys)
        after = self.database_snapshot()
        self.assertTrue(before["recipe"] == after["recipe"], "Shared recipes must remain unchanged.")
        for table, key_index in (("auth_attempt", 1), ("auth_quota", 0)):
            expected = [row for row in before[table] if row[key_index] not in self.own_keys]
            self.assertTrue(expected == after[table], "Other account and shared IP counters must remain unchanged.")
        self.assertEqual(self.other_client.get("/favorites").status_code, 200)
        self.assertIn(b"Account deleted", self.client.get("/dashboard").data)

    def test_delete_revokes_other_sessions_and_clears_remember_cookie(self):
        self.seed_related_records()
        cookie_name = self.app.config["SESSION_COOKIE_NAME"]
        old_cookie = self.second_client.get_cookie(cookie_name).value
        remember_name = self.app.config.get("REMEMBER_COOKIE_NAME", "remember_token")
        with self.app.app_context():
            self.client.set_cookie(remember_name, encode_cookie(str(self.user_id)))

        response = self.delete_account()

        self.assertEqual(response.status_code, 302)
        response_cookies = SimpleCookie()
        for header in response.headers.getlist("Set-Cookie"):
            response_cookies.load(header)
        self.assertIn(remember_name, response_cookies)
        self.assertEqual(response_cookies[remember_name].value, "")
        self.assertIsNone(self.client.get_cookie(remember_name))
        self.assertEqual(self.client.get("/favorites").status_code, 302)
        self.second_client.set_cookie(cookie_name, old_cookie)
        self.assertEqual(self.second_client.get("/favorites").status_code, 302)

    def test_delete_rolls_back_all_records_on_database_failure(self):
        self.seed_related_records()
        with self.app.app_context():
            db.session.execute(text(
                "CREATE TRIGGER reject_account_delete BEFORE DELETE ON user "
                f"WHEN OLD.id = {int(self.user_id)} "
                "BEGIN SELECT RAISE(ABORT, 'forced_delete_failure'); END"
            ))
            db.session.commit()
        before = self.database_snapshot()

        response = self.delete_account()

        self.assertEqual(response.status_code, 500)
        self.assert_account_form(response)
        for internal_detail in (b"forced_delete_failure", b"IntegrityError", b"DELETE FROM", b"sqlalchemy"):
            self.assertNotIn(internal_detail, response.data)
        self.assertTrue(before == self.database_snapshot(), "Deletion failure must roll back every related row.")
        self.assertEqual(self.client.get("/favorites").status_code, 200)
