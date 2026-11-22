from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy.exc import StatementError

from app import prepare_database_file
from tests.base import CogniCookTestCase


class TestAuditRegressions(CogniCookTestCase):
    def test_framework_exception_logging_omits_exception_values_and_token_paths(self):
        error = RuntimeError("private-error-value-marker")
        with self.app.test_request_context("/account/reset/private-path-marker"):
            with self.assertLogs(self.app.logger, level="ERROR") as captured:
                self.app.log_exception((type(error), error, error.__traceback__))
        logged = "\n".join(captured.output)
        self.assertIn("RuntimeError", logged)
        self.assertNotIn("private-error-value-marker", logged)
        self.assertNotIn("private-path-marker", logged)

    def test_corrupt_database_does_not_silently_select_an_empty_database(self):
        with TemporaryDirectory(prefix="cognicook-corrupt-db-") as directory:
            original = Path(directory) / "original.db"
            original.write_bytes(b"not a sqlite database")
            with patch.dict(self.app.config, {"DATABASE_FILE": str(original)}):
                with self.assertRaises(RuntimeError):
                    prepare_database_file(self.app)
                self.assertEqual(self.app.config["DATABASE_FILE"], str(original))
            self.assertEqual(original.read_bytes(), b"not a sqlite database")
            self.assertEqual([path.name for path in Path(directory).iterdir()], ["original.db"])

    def test_non_ascii_csrf_token_is_a_bad_request(self):
        self.get_csrf_token("/login")

        with (
            patch.dict(self.app.config, {"PROPAGATE_EXCEPTIONS": False}),
            patch.object(self.app.logger, "disabled", True),
        ):
            response = self.client.post("/login", data={"csrf_token": "\u0100"})

        self.assertEqual(response.status_code, 400)

    def test_malformed_return_url_falls_back_to_dashboard(self):
        with (
            patch.dict(self.app.config, {"PROPAGATE_EXCEPTIONS": False}),
            patch.object(self.app.logger, "disabled", True),
        ):
            response = self.client.get("/recipe/1", query_string={"next": "http://["})

        self.assertEqual(response.status_code, 200)
        self.assertIn('href="/dashboard" class="btn btn-neon-secondary w-100"', response.get_data(as_text=True))

    def test_recipe_id_outside_sqlite_integer_range_returns_not_found(self):
        with (
            patch.dict(self.app.config, {"PROPAGATE_EXCEPTIONS": False}),
            patch.object(self.app.logger, "disabled", True),
        ):
            response = self.client.get(f"/recipe/{2 ** 63}")

        self.assertEqual(response.status_code, 404)

    def test_database_error_logs_omit_sensitive_bound_parameters(self):
        email_marker = "audit-bound-email@example.test"
        credential_marker = "audit-bound-credential-marker"
        error = StatementError(
            "Synthetic database failure",
            "INSERT INTO user (email, password_hash) VALUES (?, ?)",
            (email_marker, credential_marker),
            RuntimeError("Synthetic database failure"),
        )

        with self.app.test_request_context("/register", method="POST"):
            with self.assertLogs(self.app.logger, level="ERROR") as captured:
                response = self.app.handle_user_exception(error)

        self.assertEqual(response[1], 500)
        logged_text = "\n".join(captured.output)
        self.assertFalse(email_marker in logged_text, "Database logs disclosed a bound email")
        self.assertFalse(credential_marker in logged_text, "Database logs disclosed a bound credential")
        self.assertIn("StatementError", logged_text)

    def test_three_known_ingredients_separated_by_spaces_are_searchable(self):
        response = self.client.get(
            "/recommendations", query_string={"ingredients": "onion tomato potato"}
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("Exact Recipe Matches", response.get_data(as_text=True))

    def test_unrecognized_ingredient_does_not_satisfy_search_minimum(self):
        response = self.client.get(
            "/recommendations", query_string={"ingredients": "onion,tomato,zzzxxyy"}
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/dashboard")

    def test_wrong_password_preserves_pending_save_and_return_target(self):
        self.create_user(password="Audit recipe account passphrase 927")
        token = self.get_csrf_token("/login?save_recipe=1&next=/recipe/1")

        response = self.client.post(
            "/login",
            data={
                "username": "tester_user",
                "password": "incorrect password",
                "save_recipe": "1",
                "next": "/recipe/1",
                "csrf_token": token,
            },
        )

        self.assertEqual(response.status_code, 200)
        body = response.get_data(as_text=True)
        self.assertIn('name="save_recipe" value="1"', body)
        self.assertIn('name="next" value="/recipe/1"', body)
