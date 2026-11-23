from unittest.mock import patch

from tests.base import CogniCookTestCase, User, db


class TestAccount(CogniCookTestCase):
    password = "Quiet7! orchard kitchen lantern"

    def setUp(self):
        super().setUp()
        self.user_id = self.create_user(password=self.password)
        self.login_user(password=self.password)

    def change_password(self, new_password, **overrides):
        fields = {
            "current_password": self.password,
            "new_password": new_password,
            "confirm_password": new_password,
            "csrf_token": self.get_csrf_token("/account"),
        }
        fields.update(overrides)
        return self.client.post("/account/password", data=fields)

    def test_account_is_private_and_shows_only_own_read_only_details(self):
        self.create_user(username="another_cook", email="another@example.test")
        response = self.client.get("/account")
        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn("My Account", body)
        self.assertIn("Manage your profile, password, and account settings.", body)
        self.assertIn("tester_user", body)
        self.assertIn("tester@example.com", body)
        self.assertNotIn("another@example.test", body)
        self.assertNotIn("Account creation", body)
        self.assertNotIn('name="email"', body)
        self.assertNotIn('name="user_id"', body)
        self.assertNotIn("password_hash", body)
        self.assertLess(body.index("Account Details"), body.index("Change Password"))
        self.assertLess(body.index("Change Password"), body.index("Account Deletion"))
        self.assertEqual(self.app.test_client().get("/account").status_code, 302)

    def test_navbar_order_and_active_account_link(self):
        body = self.client.get("/account").get_data(as_text=True)
        navbar = body.split('<nav ', 1)[1].split('</nav>', 1)[0]
        self.assertLess(navbar.index('>Dashboard</a>'), navbar.index('>Account</a>'))
        self.assertLess(navbar.index('>Account</a>'), navbar.index('>Favorites</a>'))
        self.assertNotIn('>Password</a>', navbar)
        self.assertIn('href="/account" class="btn btn-neon-secondary" aria-current="page"', navbar)

    def test_old_password_get_redirects_to_account(self):
        response = self.client.get("/account/password")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "/account")

    def test_password_errors_render_account_without_repopulating_secrets(self):
        invalid = [
            ("short", {}, "new-password", "at least 8 characters"),
            ("x" * 257, {}, "new-password", "Password is too long."),
            ("N7! kitchen garden", {"current_password": "incorrect marker"},
             "current-password", "Current password is incorrect."),
            ("N7! kitchen garden", {"confirm_password": "mismatch marker"},
             "confirm-password", "Passwords do not match."),
            (self.password, {}, "new-password", "must be different from your current password"),
        ]
        for new_password, overrides, field_id, message in invalid:
            with self.subTest(field=field_id, message=message):
                response = self.change_password(new_password, **overrides)
                self.assertIn(response.status_code, (200, 400))
                body = response.get_data(as_text=True)
                self.assertIn("My Account", body)
                self.assertNotIn('class="flash-stack"', body)
                feedback = body.split(f'id="{field_id}-feedback"', 1)[1].split("</div>", 1)[0]
                self.assertIn("is-visible", feedback)
                self.assertIn(message, feedback)
                self.assertNotIn('value="' + new_password + '"', body)
                with self.app.app_context():
                    self.assertTrue(db.session.get(User, self.user_id).check_password(self.password))

    def test_each_change_password_field_has_a_toggle_and_feedback(self):
        body = self.client.get("/account").get_data(as_text=True)
        form = body.split('id="change-password-form"', 1)[1].split("</form>", 1)[0]
        self.assertEqual(form.count("data-password-toggle"), 3)
        for field_id in ("current-password", "new-password", "confirm-password"):
            with self.subTest(field=field_id):
                self.assertIn(f'aria-controls="{field_id}"', form)
                self.assertIn(f'aria-describedby="{field_id}-feedback', form)
                self.assertIn(f'id="{field_id}-feedback"', form)

    def test_password_success_returns_to_account_after_required_reauthentication(self):
        replacement = "Orchard 7! café 栗"
        response = self.change_password(replacement)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.location)
        self.assertEqual(self.client.get("/account").status_code, 302)
        login_csrf = self.get_csrf_token(response.location)
        response = self.client.post("/login", data={
            "username": "tester_user", "password": replacement,
            "next": "/account", "csrf_token": login_csrf,
        }, follow_redirects=True)
        self.assertIn(b"My Account", response.data)
        self.assertIn(b"Password changed", response.data)
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertTrue(user.check_password(replacement))
            self.assertFalse(user.check_password(self.password))

    def test_password_change_requires_registration_composition(self):
        invalid = (
            ("rice7pot!", b"Password must include at least one uppercase letter."),
            ("RicePot!", b"Password must include at least one number."),
            ("Rice9 Pot", b"Password must include at least one special symbol."),
            ("Password123", b"Password is too common"),
        )
        for new_password, message in invalid:
            with self.subTest(message=message):
                response = self.change_password(new_password)
                self.assertIn(b"My Account", response.data)
                self.assertIn(message, response.data)
        with self.app.app_context():
            self.assertTrue(db.session.get(User, self.user_id).check_password(self.password))

    def test_password_csrf_and_rate_limits_are_preserved(self):
        self.assertEqual(self.client.post("/account/password", data={}).status_code, 400)
        with patch.dict(self.app.config, {"AUTH_RATE_LIMIT_MAX_ATTEMPTS": 1}):
            self.change_password("N7! kitchen garden", current_password="wrong")
            self.assertEqual(self.change_password("N7! kitchen garden").status_code, 429)

    def test_delete_dialog_has_named_warning_and_explicit_confirmation(self):
        body = self.client.get("/account").get_data(as_text=True)
        self.assertIn('<dialog', body)
        self.assertIn('aria-labelledby="delete-account-title"', body)
        self.assertIn('aria-describedby="delete-account-warning"', body)
        self.assertIn('autocomplete="current-password"', body)
        self.assertIn('name="confirm_delete" value="yes"', body)
        self.assertIn("Cancel", body)
        self.assertIn("Confirm Delete", body)
        self.assertIn("Permanently delete your account and associated personal data. This action cannot be undone.", body)
