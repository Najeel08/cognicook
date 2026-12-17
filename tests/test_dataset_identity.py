from unittest.mock import patch

from pandas import DataFrame
from sqlalchemy import text

from tests.base import CogniCookTestCase, Favorite, IntegrityError, Recipe, db, replace_recipe_rows


def dataset_row(source_id, title, ingredients="onion,tomato,potato,salt,oil"):
    return {
        "source_id": source_id,
        "title": title,
        "ingredients": ingredients,
        "instructions": "Cook until ready.",
        "diet_type": "veg",
        "difficulty": "easy",
        "cooking_time": 20,
    }


class TestDatasetIdentity(CogniCookTestCase):
    def test_conflicting_ids_cannot_silently_drop_a_favorite_during_deduplication(self):
        from services.data_loader import replace_recipe_data
        from tests.base import BASE_DIR

        user_id = self.create_user()
        with self.app.app_context():
            replace_recipe_rows([dataset_row("saved", "Curry")])
            original = Recipe.query.one().id
            db.session.add(Favorite(user_id=user_id, recipe_id=original))
            db.session.commit()
            rows = [dataset_row("new", "Curry"), dataset_row("saved", "Curry")]
            with patch("services.data_loader.pd.read_csv", return_value=DataFrame(rows)):
                with self.assertRaises(ValueError):
                    replace_recipe_data(BASE_DIR / "dataset" / "recipes.csv")
            self.assertEqual(Favorite.query.one().recipe_id, original)
            self.assertEqual(Recipe.query.one().source_id, "saved")

    def test_new_variant_does_not_take_exact_legacy_match_and_its_favorite(self):
        user_id = self.create_user()
        with self.app.app_context():
            original = Recipe.query.filter_by(title="Simple Curry").one().id
            db.session.add(Favorite(user_id=user_id, recipe_id=original))
            db.session.commit()
            replace_recipe_rows([
                dataset_row("new", "Simple Curry", "carrot,garlic,oil"),
                dataset_row("original", "Simple Curry"),
            ])
            self.assertEqual(Recipe.query.filter_by(source_id="original").one().id, original)
            self.assertEqual(Favorite.query.one().recipe.source_id, "original")

    def test_ambiguous_legacy_edits_leave_original_untouched(self):
        with self.app.app_context():
            with self.assertRaisesRegex(ValueError, "Ambiguous"):
                replace_recipe_rows([
                    dataset_row("one", "Simple Curry", "carrot,garlic,oil"),
                    dataset_row("two", "Simple Curry", "carrot,ginger,oil"),
                ])
            self.assertEqual(Recipe.query.count(), 6)
            self.assertIsNone(Recipe.query.filter_by(title="Simple Curry").one().source_id)

    def test_bootstrap_applies_title_capitalization_edits(self):
        from services.data_loader import bootstrap_recipe_data

        with self.app.app_context():
            replace_recipe_rows([dataset_row("curry-a", "sample curry")])
            recipe_id = Recipe.query.one().id
            with patch("services.data_loader.load_dataset_rows", return_value=[
                dataset_row("curry-a", "Sample Curry"),
            ]):
                self.assertEqual(bootstrap_recipe_data("unused-fixture-path.csv"), 1)
            self.assertEqual(db.session.get(Recipe, recipe_id).title, "Sample Curry")

    def test_import_rejects_invalid_rows_before_replacing_recipes_or_favorites(self):
        from services.data_loader import bootstrap_recipe_data, replace_recipe_data
        from tests.base import BASE_DIR

        user_id = self.create_user()
        rows = [dataset_row("new-a", "New Recipe"), dataset_row("new-b", "")]
        with self.app.app_context():
            recipe = Recipe.query.filter_by(title="Simple Curry").one()
            db.session.add(Favorite(user_id=user_id, recipe_id=recipe.id))
            db.session.commit()
            original_ids = {item.id for item in Recipe.query.all()}
            with patch("services.data_loader.pd.read_csv", return_value=DataFrame(rows)):
                for import_data in (bootstrap_recipe_data, replace_recipe_data):
                    with self.subTest(importer=import_data.__name__):
                        with self.assertRaisesRegex(ValueError, "No recipes were changed"):
                            import_data(BASE_DIR / "dataset" / "recipes.csv")
                        self.assertEqual({item.id for item in Recipe.query.all()}, original_ids)
                        self.assertEqual(Favorite.query.one().recipe_id, recipe.id)

    def test_migration_records_legacy_highest_id_before_any_recipe_is_removed(self):
        from app import ensure_recipe_schema
        from models.recipe import RecipeSequence
        with self.app.app_context():
            row = dataset_row("legacy-high", "Retired legacy recipe")
            row.update(id=900, cleaned_ingredients=row["ingredients"])
            db.session.execute(Recipe.__table__.insert().values(**row))
            RecipeSequence.query.delete()
            db.session.commit()
            ensure_recipe_schema()
            replace_recipe_rows([dataset_row("kept", "Simple Curry")])
            replace_recipe_rows([dataset_row("kept", "Simple Curry"), dataset_row("new", "New dish")])
            self.assertGreater(Recipe.query.filter_by(source_id="new").one().id, 900)

    def test_source_identity_preserves_recipe_url_and_favorite_after_content_edits(self):
        user_id = self.create_user()
        with self.app.app_context():
            replace_recipe_rows([dataset_row("dish-a", "Original Curry")])
            original_id = Recipe.query.one().id
            db.session.add(Favorite(user_id=user_id, recipe_id=original_id))
            db.session.commit()

            replace_recipe_rows([
                dataset_row("dish-a", "Renamed Curry", "onion,tomato,carrot,salt,oil")
            ])

            recipe = db.session.get(Recipe, original_id)
            self.assertIsNotNone(recipe)
            self.assertEqual(recipe.title, "Renamed Curry")
            self.assertIn("carrot", recipe.ingredient_list())
            self.assertEqual(Favorite.query.one().recipe_id, original_id)

        response = self.client.get(f"/recipe/{original_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Renamed Curry", response.data)

    def test_reordering_dataset_rows_does_not_change_recipe_ids(self):
        rows = [dataset_row("dish-a", "First Curry"), dataset_row("dish-b", "Second Curry")]
        with self.app.app_context():
            replace_recipe_rows(rows)
            original_ids = {recipe.title: recipe.id for recipe in Recipe.query.all()}

            replace_recipe_rows(list(reversed(rows)))

            self.assertEqual(
                {recipe.title: recipe.id for recipe in Recipe.query.all()},
                original_ids,
            )

    def test_reordering_legacy_rows_does_not_change_recipe_ids(self):
        rows = [dataset_row("unused-a", "First Curry"), dataset_row("unused-b", "Second Curry")]
        for row in rows:
            row.pop("source_id")
        with self.app.app_context():
            replace_recipe_rows(rows)
            original_ids = {recipe.title: recipe.id for recipe in Recipe.query.all()}

            replace_recipe_rows(list(reversed(rows)))

            self.assertEqual(
                {recipe.title: recipe.id for recipe in Recipe.query.all()},
                original_ids,
            )

    def test_removed_recipe_id_is_not_reused_by_a_later_import(self):
        kept = dataset_row("dish-a", "Kept Curry")
        with self.app.app_context():
            replace_recipe_rows([kept, dataset_row("dish-b", "Removed Curry")])
            removed_id = Recipe.query.filter_by(title="Removed Curry").one().id

            replace_recipe_rows([kept])
            replace_recipe_rows([kept, dataset_row("dish-c", "Different Curry")])

            self.assertIsNone(db.session.get(Recipe, removed_id))
            self.assertNotEqual(
                Recipe.query.filter_by(title="Different Curry").one().id,
                removed_id,
            )

        self.assertEqual(self.client.get(f"/recipe/{removed_id}").status_code, 404)

    def test_first_source_id_import_preserves_existing_recipe_identity(self):
        user_id = self.create_user()
        with self.app.app_context():
            original_id = Recipe.query.filter_by(title="Simple Curry").one().id
            db.session.add(Favorite(user_id=user_id, recipe_id=original_id))
            db.session.commit()

            replace_recipe_rows([
                dataset_row("legacy-curry", "Simple Curry", "onion,tomato,carrot,salt,oil")
            ])

            recipe = db.session.get(Recipe, original_id)
            self.assertIsNotNone(recipe)
            self.assertIn("carrot", recipe.ingredient_list())
            self.assertEqual(Favorite.query.one().recipe_id, original_id)

    def test_database_rejection_rolls_back_recipe_edits_and_favorites(self):
        user_id = self.create_user()
        with self.app.app_context():
            original_id = Recipe.query.filter_by(title="Simple Curry").one().id
            db.session.add(Favorite(user_id=user_id, recipe_id=original_id))
            db.session.commit()
            original_recipes = [
                (recipe.id, recipe.title, recipe.ingredients)
                for recipe in Recipe.query.order_by(Recipe.id).all()
            ]
            original_favorites = [
                (favorite.id, favorite.user_id, favorite.recipe_id)
                for favorite in Favorite.query.order_by(Favorite.id).all()
            ]
            db.session.execute(text(
                "CREATE TRIGGER reject_test_import BEFORE INSERT ON recipe "
                "WHEN NEW.title = 'Rejected Import' "
                "BEGIN SELECT RAISE(ABORT, 'test import rejected'); END"
            ))
            db.session.commit()
            replacement = [
                dataset_row("unused-a", "Simple Curry", "carrot,onion,salt,oil"),
                dataset_row("unused-b", "Rejected Import"),
            ]
            # Legacy imports remain supported; the trigger exercises a real
            # database failure after replacement work has begun.
            for row in replacement:
                row.pop("source_id")

            with self.assertRaises(IntegrityError):
                replace_recipe_rows(replacement)

            self.assertEqual(
                [(recipe.id, recipe.title, recipe.ingredients)
                 for recipe in Recipe.query.order_by(Recipe.id).all()],
                original_recipes,
            )
            self.assertEqual(
                [(favorite.id, favorite.user_id, favorite.recipe_id)
                 for favorite in Favorite.query.order_by(Favorite.id).all()],
                original_favorites,
            )
