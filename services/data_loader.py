import logging
import re
from collections import Counter, defaultdict
from pathlib import Path

import pandas as pd
from sqlalchemy.exc import SQLAlchemyError

from extensions import db
from models.favorite import Favorite
from models.recipe import Recipe
from services.recipe_service import invalidate_recipe_similarity_cache
from utils.ingredient_cleaner import normalize_ingredient_text, normalize_search_text
from utils.ingredient_measurements import serialize_ingredient_measurements
from utils.validators import contains_path_traversal

REQUIRED_COLUMNS = {
    "title",
    "ingredients",
    "instructions",
    "diet_type",
    "difficulty",
    "cooking_time",
}
ALLOWED_DIFFICULTIES = {"easy", "medium", "hard"}
DIET_TYPE_ALIASES = {
    "veg": "veg",
    "vegetarian": "veg",
    "non veg": "non_veg",
    "non-veg": "non_veg",
    "non vegetarian": "non_veg",
    "non-vegetarian": "non_veg",
    "non_veg": "non_veg",
    "nonvegetarian": "non_veg",
}
ALLOWED_DIET_TYPES = {"veg", "non_veg"} | set(DIET_TYPE_ALIASES.values())
MAX_TITLE_LENGTH = 200
MAX_TEXT_LENGTH = 10000
MAX_COOKING_TIME_MINUTES = 24 * 60
LOGGER = logging.getLogger(__name__)


def validate_dataset_path(dataset_path):
    raw_path = str(dataset_path or "")
    if not raw_path or contains_path_traversal(raw_path):
        raise ValueError("Dataset path is invalid")

    path = Path(raw_path)
    if path.suffix.lower() != ".csv":
        raise ValueError("Dataset path must point to a CSV file")

    return path


def normalize_category(value):
    return normalize_search_text(value).lower()


def normalize_diet_type(value):
    normalized = normalize_category(value).replace("_", " ")
    return DIET_TYPE_ALIASES.get(normalized, normalized.replace(" ", "_"))


def parse_int(value, default=0, minimum=0, maximum=None):
    def fallback_value():
        if default is None:
            return None
        fallback = max(default, minimum)
        if maximum is not None:
            fallback = min(fallback, maximum)
        return fallback

    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback_value()

    if parsed < minimum or (maximum is not None and parsed > maximum):
        return fallback_value()

    return parsed


def normalize_instructions(value):
    raw = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [" ".join(line.split()).strip() for line in raw.split("\n") if line.strip()]
    if not lines:
        return ""

    normalized_lines = []
    for line in lines:
        normalized = line.rstrip(". ")
        if not normalized:
            continue
        if normalized[-1] not in "!?":
            normalized = f"{normalized}."
        normalized_lines.append(normalized)

    return " ".join(normalized_lines)


def normalize_row_with_reason(row):
    source_id = str(row.get("source_id") or "").strip() or None
    if source_id and not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", source_id):
        return None, "invalid_source_id"
    title = normalize_search_text(row.get("title", ""))
    ingredients = normalize_ingredient_text(row.get("ingredients", ""))
    instructions = normalize_instructions(row.get("instructions", ""))
    diet_type = normalize_diet_type(row.get("diet_type", ""))
    difficulty = normalize_category(row.get("difficulty", ""))
    cooking_time = parse_int(
        row.get("cooking_time", 0),
        default=None,
        minimum=0,
        maximum=MAX_COOKING_TIME_MINUTES,
    )
    measurement_source = (
        row.get("ingredient_measurements")
        or row.get("measurements")
        or row.get("ingredient_measurement")
        or ""
    )

    if not title:
        return None, "missing_title"
    if len(title) > MAX_TITLE_LENGTH:
        return None, "title_too_long"
    if not ingredients:
        return None, "missing_ingredients"
    if len(ingredients) > MAX_TEXT_LENGTH:
        return None, "ingredients_too_long"
    if not instructions:
        return None, "missing_instructions"
    if len(instructions) > MAX_TEXT_LENGTH:
        return None, "instructions_too_long"
    if diet_type not in ALLOWED_DIET_TYPES:
        return None, "invalid_diet_type"
    if difficulty not in ALLOWED_DIFFICULTIES:
        return None, "invalid_difficulty"
    if cooking_time is None:
        return None, "invalid_cooking_time"

    return {
        "source_id": source_id,
        "title": title,
        "ingredients": ingredients,
        "cleaned_ingredients": ingredients,
        "instructions": instructions,
        # Accept known measurement column names while keeping the current CSV schema optional.
        "ingredient_measurements": serialize_ingredient_measurements(
            measurement_source,
            known_ingredients=ingredients,
        ),
        "diet_type": diet_type,
        "difficulty": difficulty,
        "cooking_time": cooking_time,
    }, None


def normalize_row(row):
    normalized, _reason = normalize_row_with_reason(row)
    return normalized


def recipe_identity(row):
    return row["title"].casefold(), frozenset(row["ingredients"].split(","))


def recipe_fingerprint_from_row(row):
    return (
        row.get("source_id"),
        row["title"],
        row["ingredients"],
        row.get("cleaned_ingredients") or normalize_ingredient_text(row["ingredients"]),
        row["instructions"],
        row.get("ingredient_measurements") or "",
        row["diet_type"],
        row["difficulty"],
        row["cooking_time"],
    )


def recipe_fingerprint_from_model(recipe):
    return (
        recipe.source_id,
        recipe.title,
        recipe.ingredients,
        recipe.cleaned_ingredients or normalize_ingredient_text(recipe.ingredients),
        recipe.instructions,
        recipe.ingredient_measurements or "",
        recipe.diet_type or "",
        recipe.difficulty or "",
        recipe.cooking_time or 0,
    )


def load_dataset_rows(dataset_path, *, reject_invalid=False):
    path = validate_dataset_path(dataset_path)
    if not path.exists():
        raise FileNotFoundError(f"Dataset not found: {path}")

    dataframe = pd.read_csv(path, encoding="utf-8-sig", dtype=str, keep_default_na=False)
    if not REQUIRED_COLUMNS.issubset(set(dataframe.columns)):
        raise ValueError("Dataset is missing one or more required columns")

    normalized_rows = []
    seen_keys = {}
    seen_sources = set()
    skipped_counts = Counter()

    for row in dataframe.to_dict("records"):
        normalized, rejection_reason = normalize_row_with_reason(row)
        if normalized is None:
            skipped_counts[rejection_reason] += 1
            continue

        unique_key = recipe_identity(normalized)
        source_id = normalized["source_id"]
        if unique_key in seen_keys:
            if source_id != seen_keys[unique_key]:
                raise ValueError("Duplicate recipe has conflicting source IDs")
            skipped_counts["duplicate_recipe"] += 1
            continue

        if source_id:
            if source_id in seen_sources:
                raise ValueError("Dataset contains duplicate source IDs")
            seen_sources.add(source_id)
        seen_keys[unique_key] = source_id
        normalized_rows.append(normalized)

    if skipped_counts:
        skipped_summary = ", ".join(
            f"{reason}={count}" for reason, count in sorted(skipped_counts.items())
        )
        LOGGER.info(
            "Loaded %s recipe rows from %s; skipped %s rows (%s).",
            len(normalized_rows),
            path,
            sum(skipped_counts.values()),
            skipped_summary,
        )
        if reject_invalid and any(reason != "duplicate_recipe" for reason in skipped_counts):
            raise ValueError(f"Dataset contains invalid recipes ({skipped_summary}). No recipes were changed.")

    return normalized_rows


def match_existing_recipes(rows, existing):
    """Reserve stable IDs and exact legacy matches before considering title edits."""
    by_source = {recipe.source_id: recipe for recipe in existing if recipe.source_id}
    by_title = defaultdict(list)
    for recipe in existing:
        by_title[recipe.title.casefold()].append(recipe)

    matches = {}
    reserved = set()
    seen_sources = set()
    for index, row in enumerate(rows):
        source_id = row.get("source_id")
        if not source_id:
            continue
        if source_id in seen_sources:
            raise ValueError("Dataset contains duplicate source IDs")
        seen_sources.add(source_id)
        if source_id in by_source:
            matches[index] = by_source[source_id]
            reserved.add(matches[index].id)

    for exact in (True, False):
        pending = {}
        for index, row in enumerate(rows):
            if index in matches:
                continue
            title, ingredients = recipe_identity(row)
            candidates = [
                recipe for recipe in by_title[title]
                if recipe.id not in reserved
                and (not row.get("source_id") or not recipe.source_id)
                and (not exact or set(recipe.ingredient_list()) == ingredients)
            ]
            if not candidates:
                continue
            if len(candidates) > 1 or candidates[0].id in pending:
                raise ValueError("Ambiguous legacy recipe identity; assign source IDs before importing")
            pending[candidates[0].id] = index
            matches[index] = candidates[0]
        reserved.update(pending)
    return matches


def replace_recipe_rows(rows, preserve_favorites=True):
    if not rows:
        raise ValueError("Dataset did not produce any valid recipe rows")

    try:
        existing = Recipe.query.all()
        matches = match_existing_recipes(rows, existing)
        retained = {recipe.id for recipe in matches.values()}
        for index, row in enumerate(rows):
            recipe = matches.get(index)
            if recipe is None:
                db.session.add(Recipe(**row))
            else:
                for name, value in row.items():
                    if name != "source_id" or value:
                        setattr(recipe, name, value)
        if not preserve_favorites:
            Favorite.query.delete()
        for recipe in existing:
            if recipe.id not in retained:
                db.session.delete(recipe)
        db.session.commit()
    except (SQLAlchemyError, ValueError):
        db.session.rollback()
        raise

    invalidate_recipe_similarity_cache()
    return len(rows)


def replace_recipe_data(dataset_path, preserve_favorites=True):
    rows = load_dataset_rows(dataset_path, reject_invalid=True)
    return replace_recipe_rows(rows, preserve_favorites=preserve_favorites)


def bootstrap_recipe_data(dataset_path):
    rows = load_dataset_rows(dataset_path, reject_invalid=True)
    existing_rows = Recipe.query.order_by(Recipe.id.asc()).all()
    if not existing_rows:
        return replace_recipe_rows(rows, preserve_favorites=True)

    existing_fingerprints = {recipe_fingerprint_from_model(recipe) for recipe in existing_rows}
    dataset_fingerprints = {recipe_fingerprint_from_row(row) for row in rows}
    if len(existing_rows) == len(rows) and existing_fingerprints == dataset_fingerprints:
        return 0

    return replace_recipe_rows(rows, preserve_favorites=True)
