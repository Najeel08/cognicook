import re

from tests.base import (
    CogniCookTestCase,
    BASE_DIR,
)


def luminance(color):
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in channels]
    return sum(v * weight for v, weight in zip(linear, (.2126, .7152, .0722)))


class TestDashboard(CogniCookTestCase):
    def test_light_theme_status_and_accent_text_are_readable(self):
        css = (BASE_DIR / "static/css/cognicook.css").read_text(encoding="utf-8")
        light = css.split('[data-theme="light"] {', 1)[1].split("}", 1)[0]

        background = luminance(re.search(r"--bg-main: (#[0-9a-f]{6})", light).group(1))
        for name in ("accent-orange", "accent-green", "accent-blue"):
            with self.subTest(color=name):
                pattern = rf"--{name}: (#[0-9a-f]{{6}})"
                color = (re.search(pattern, light) or re.search(pattern, css)).group(1)
                self.assertGreaterEqual((background + .05) / (luminance(color) + .05), 4.5)

    def test_dashboard_requires_at_least_one_valid_ingredient(self):
        self.register_user()
        self.login_user()
        token = self.get_csrf_token("/dashboard")

        response = self.client.post(
            "/dashboard",
            data={"ingredients": "12345", "csrf_token": token},
            follow_redirects=True,
        )

        self.assertIn("at least one valid ingredient", response.get_data(as_text=True))
        self.assertIn('role="alert"', response.get_data(as_text=True))

    def test_dashboard_only_shows_ingredient_input_before_search(self):
        self.create_user()
        response = self.login_user(username="tester@example.com")
        self.assertIn("Invalid username or password.", response.get_data(as_text=True))

        response = self.login_user()
        text = response.get_data(as_text=True)

        self.assertIn("Welcome, tester_user", text)
        self.assertIn("Available ingredients", text)
        self.assertIn("Example: bread, egg, milk, cardamom powder, butter, vanilla extract", text)
        self.assertIn("Search Recipes", text)
        self.assertNotIn("Recipe Explorer", text)
        self.assertNotIn("Simple Curry", text)

    def test_dashboard_requires_at_least_three_valid_ingredients(self):
        self.register_user()
        self.login_user()
        token = self.get_csrf_token("/dashboard")

        response = self.client.post(
            "/dashboard",
            data={"ingredients": "onion, tomato", "csrf_token": token},
            follow_redirects=True,
        )

        text = response.get_data(as_text=True)
        self.assertIn("Enter at least 3 valid ingredients", text)
        self.assertIn("Available ingredients", text)

    def test_dashboard_does_not_count_basic_staples_toward_minimum(self):
        self.register_user()
        self.login_user()
        token = self.get_csrf_token("/dashboard")

        response = self.client.post(
            "/dashboard",
            data={"ingredients": "onion, tomato, salt, water, sugar", "csrf_token": token},
            follow_redirects=True,
        )

        text = response.get_data(as_text=True)
        self.assertIn("besides salt, sugar, or water", text)
        self.assertIn("Available ingredients", text)

    def test_recipe_discovery_is_available_before_login_but_save_requires_login(self):
        response = self.client.get("/recommendations?ingredients=onion,tomato,potato,oil")
        text = response.get_data(as_text=True)

        self.assertEqual(response.status_code, 200)
        self.assertIn("Simple Curry", text)
        self.assertIn("Log in to Save", text)
        self.assertNotIn(">Save</button>", text)

    def test_root_redirects_visitors_to_dashboard(self):
        response = self.client.get("/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers.get("Location"), "/dashboard")

    def test_primary_button_text_has_sufficient_contrast_across_gradient(self):
        stylesheet = (BASE_DIR / "static" / "css" / "cognicook.css").read_text(encoding="utf-8")
        foreground = re.search(r"--primary-text: (#[a-fA-F0-9]{6})", stylesheet).group(1)
        gradient = re.search(r"--primary-gradient: ([^;]+)", stylesheet).group(1)
        stops = re.findall(r"#[a-fA-F0-9]{6}", gradient)
        for background in stops:
            values = sorted([luminance(foreground), luminance(background)])
            self.assertGreaterEqual((values[1] + .05) / (values[0] + .05), 4.5)
