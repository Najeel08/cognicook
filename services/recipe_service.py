import re
import threading
from difflib import get_close_matches

from flask import current_app, has_app_context
from sqlalchemy import event
from sqlalchemy.orm import Session, object_session
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from models.recipe import Recipe
from utils.ingredient_cleaner import SPLIT_PATTERN, clean_ingredients, normalize_search_text
from utils.pagination import paginate_list

BASIC_INGREDIENTS = {"salt", "water", "sugar"}
DIET_OPTIONS = ("veg", "non_veg")
DIFFICULTY_OPTIONS = ("easy", "medium", "hard")
SIMILAR_SORT_OPTIONS = ("relevance", "title_asc", "title_desc", "time_asc", "time_desc")
MIN_SIMILAR_MATCH_COUNT = 2
MIN_SIMILAR_MATCH_RATIO = 0.5
INGREDIENT_MATCH_ALIASES = {
    "salted cod": {"cod"},
    "seer fish": {"fish"},
    "anchovy": {"fish"},
    "black pepper": {"pepper"},
    "pepper": {"black pepper"},
    "cardamom": {"cardamom powder"},
    "cardamom powder": {"cardamom"},
    "chocolate chips": {"chocolate"},
    "chocolate syrup": {"chocolate"},
    "cocoa powder": {"cocoa"},
    "coriander": {"coriander leaves", "coriander powder"},
    "coriander leaves": {"coriander"},
    "coriander powder": {"coriander"},
    "cumin": {"cumin seeds", "cumin powder"},
    "cumin powder": {"cumin", "cumin seeds"},
    "cumin seeds": {"cumin", "cumin powder"},
    "fennel": {"fennel seeds", "fennel powder"},
    "fennel powder": {"fennel", "fennel seeds"},
    "fennel seeds": {"fennel", "fennel powder"},
    "garlic powder": {"garlic"},
    "green peas": {"peas"},
    "lemon juice": {"lemon"},
    "mint leaves": {"mint"},
    "peas": {"green peas"},
    "rice flour": {"rice powder"},
    "rice powder": {"rice flour"},
    "semiya": {"vermicelli"},
    "turmeric": {"turmeric powder"},
    "turmeric powder": {"turmeric"},
    "vanilla": {"vanilla essence", "vanilla extract"},
    "vanilla essence": {"vanilla", "vanilla extract"},
    "vanilla extract": {"vanilla", "vanilla essence"},
    "vermicelli": {"semiya"},
}

GENERIC_HEAD_ALIASES = {
    "olives": {"olive", "olives"},
}

_similarity_cache_lock = threading.RLock()

WORD_PATTERN = re.compile(r"[a-z]+")
TITLE_STOPWORDS = {"recipe", "dish"}
TITLE_MATCH_THRESHOLD = 0.75


def invalidate_recipe_similarity_cache(*_args, **_kwargs):
    if has_app_context():
        with _similarity_cache_lock:
            current_app.extensions.pop("recipe_similarity_cache", None)


@event.listens_for(Recipe, "after_insert")
@event.listens_for(Recipe, "after_update")
@event.listens_for(Recipe, "after_delete")
def _clear_recipe_similarity_cache(_mapper, _connection, recipe):
    object_session(recipe).info["recipes_changed"] = True
    invalidate_recipe_similarity_cache()


@event.listens_for(Session, "after_transaction_end")
def _clear_transaction_recipe_cache(session, transaction):
    # A query between flush and commit/rollback can rebuild either cache.
    if transaction.parent is None and session.info.pop("recipes_changed", False):
        invalidate_recipe_similarity_cache()


def get_filter_options():
    return {
        "diets": DIET_OPTIONS,
        "difficulties": DIFFICULTY_OPTIONS,
    }


def normalize_query_words(value):
    text = str(value or "").lower().replace("&", " and ")
    return WORD_PATTERN.findall(text)


def get_ingredient_vocabulary():
    with _similarity_cache_lock:
        cache = current_app.extensions.setdefault("recipe_similarity_cache", {})
        if "ingredient_vocabulary" in cache:
            return cache["ingredient_vocabulary"]

        recipes = Recipe.query.order_by(Recipe.id.asc()).all()
        vocabulary = {
            ingredient
            for recipe in recipes
            for ingredient in recipe.ingredient_list()
            if ingredient
        }
        vocabulary.update(
            alias
            for ingredient in tuple(vocabulary)
            for alias in ingredient_match_terms(ingredient)
        )
        max_words = max((len(ingredient.split()) for ingredient in vocabulary), default=1)

        cache["ingredient_vocabulary"] = (frozenset(vocabulary), max_words)
        return cache["ingredient_vocabulary"]


def extract_known_ingredients(text, vocabulary, max_words):
    if not vocabulary:
        return []

    words = normalize_query_words(text)
    if not words:
        return []

    single_word_ingredients = {
        ingredient
        for ingredient in vocabulary
        if " " not in ingredient and ingredient not in BASIC_INGREDIENTS
    }
    ingredients = []
    index = 0
    while index < len(words):
        matched_tokens = None
        matched_length = 0

        for length in range(min(max_words, len(words) - index), 0, -1):
            phrase = " ".join(words[index:index + length])
            normalized_tokens = clean_ingredients(phrase)
            if normalized_tokens and all(token in vocabulary for token in normalized_tokens):
                matched_tokens = normalized_tokens
                matched_length = length
                break

        if matched_tokens:
            ingredients.extend(matched_tokens)
            index += matched_length
            continue

        word = words[index]
        if len(word) >= 5:
            close_matches = get_close_matches(word, single_word_ingredients, n=1, cutoff=0.84)
            if close_matches:
                ingredients.append(close_matches[0])

        index += 1

    return list(dict.fromkeys(ingredients))


def parse_ingredient_query(text, known_only=False):
    vocabulary, max_words = get_ingredient_vocabulary()
    # Only infer phrase boundaries within a single user-entered item.
    parts = SPLIT_PATTERN.split(str(text or "").replace("&", ",").replace("/", ","))
    extracted = []
    for part in parts:
        tokens = clean_ingredients(part)
        if tokens and all(token in vocabulary for token in tokens):
            extracted.extend(tokens)
        elif part.strip():
            extracted.extend(extract_known_ingredients(part, vocabulary, max_words))
    cleaned = list(dict.fromkeys(extracted)) if extracted or known_only else clean_ingredients(text)
    return cleaned, ", ".join(cleaned)


def ingredient_match_terms(ingredient):
    normalized = normalize_search_text(ingredient).lower()
    if not normalized:
        return set()

    terms = {normalized}
    terms.update(INGREDIENT_MATCH_ALIASES.get(normalized, set()))

    words = normalized.split()
    if len(words) > 1:
        terms.update(GENERIC_HEAD_ALIASES.get(words[-1], set()))

    word_set = set(words)
    if "cod" in word_set:
        terms.add("cod")
    if normalized == "fish" or normalized.endswith(" fish"):
        terms.add("fish")

    return terms


def recipe_ingredient_matches_user(ingredient, user_ingredient_set):
    return bool(ingredient_match_terms(ingredient) & user_ingredient_set)


def matched_recipe_ingredients(recipe_ingredients, user_ingredient_set):
    return sorted(
        ingredient
        for ingredient in recipe_ingredients
        if recipe_ingredient_matches_user(ingredient, user_ingredient_set)
    )


def missing_recipe_ingredients(recipe_ingredients, user_ingredient_set):
    return sorted(
        ingredient
        for ingredient in recipe_ingredients
        if not recipe_ingredient_matches_user(ingredient, user_ingredient_set)
    )


def ingredient_feature_text(ingredients):
    terms = []
    for ingredient in ingredients:
        for normalized in sorted(ingredient_match_terms(ingredient)):
            if not normalized:
                continue
            if " " in normalized:
                terms.append(normalized.replace(" ", "_"))
            terms.extend(normalized.split())
    return " ".join(terms)


def required_recipe_ingredients(recipe):
    return set(recipe.ingredient_list()) - BASIC_INGREDIENTS


def entered_user_ingredient_set(user_ingredients):
    return set(user_ingredients) - BASIC_INGREDIENTS


def recipe_query_text(recipe):
    required_ingredients = sorted(required_recipe_ingredients(recipe))
    return ingredient_feature_text(required_ingredients)


def title_relevance_score(recipe, query_text):
    query_words = [
        word for word in normalize_query_words(query_text)
        if word not in TITLE_STOPWORDS and word not in BASIC_INGREDIENTS
    ]
    title_words = normalize_query_words(recipe.title)
    if not query_words or not title_words:
        return 0.0

    unique_query_words = set(query_words)
    unique_title_words = set(title_words)
    token_ratio = len(unique_query_words & unique_title_words) / len(unique_query_words)
    normalized_query = " ".join(query_words)
    normalized_title = " ".join(title_words)
    phrase_bonus = 1.0 if normalized_query and normalized_query in normalized_title else 0.0
    exact_bonus = 1.0 if normalized_query == normalized_title else 0.0
    return min(1.0, (token_ratio * 0.65) + (phrase_bonus * 0.25) + (exact_bonus * 0.10))


def best_title_relevance_score(recipe, *query_texts):
    return max((title_relevance_score(recipe, query_text) for query_text in query_texts if query_text), default=0.0)


def build_similarity_index():
    with _similarity_cache_lock:
        cache = current_app.extensions.setdefault("recipe_similarity_cache", {})
        if "similarity_index" in cache:
            return cache["similarity_index"]

        recipes = Recipe.query.order_by(Recipe.id.asc()).all()
        recipe_texts = [recipe_query_text(recipe) for recipe in recipes]
        vectorizer = TfidfVectorizer()
        analyzer = vectorizer.build_analyzer()
        matrix = vectorizer.fit_transform(recipe_texts) if any(map(analyzer, recipe_texts)) else None
        cache["similarity_index"] = {
            "recipe_positions": {recipe.id: index for index, recipe in enumerate(recipes)},
            "vectorizer": vectorizer if matrix is not None else None,
            "matrix": matrix,
        }
        return cache["similarity_index"]


def score_recipes_by_similarity(user_ingredients):
    similarity_index = build_similarity_index()
    vectorizer = similarity_index["vectorizer"]
    matrix = similarity_index["matrix"]
    if vectorizer is None or matrix is None:
        return {}

    query_ingredients = [ingredient for ingredient in user_ingredients if ingredient not in BASIC_INGREDIENTS] or user_ingredients
    query_text = ingredient_feature_text(query_ingredients)
    query_vector = vectorizer.transform([query_text])
    all_scores = cosine_similarity(query_vector, matrix).flatten()
    return {
        recipe_id: all_scores[position]
        for recipe_id, position in similarity_index["recipe_positions"].items()
    }


def apply_similar_filters(filters):
    query = Recipe.query.order_by(Recipe.id.asc())

    if filters["diet"]:
        query = query.filter(Recipe.diet_type == filters["diet"])

    if filters["difficulty"]:
        query = query.filter(Recipe.difficulty == filters["difficulty"])

    return query


def sort_strict_matches(matches, user_ingredients, ingredients_text, normalized_input):
    user_ingredient_set = entered_user_ingredient_set(user_ingredients)
    similarity_scores = score_recipes_by_similarity(user_ingredients)

    def sort_key(recipe):
        recipe_ingredients = required_recipe_ingredients(recipe)
        matched_count = len(matched_recipe_ingredients(recipe_ingredients, user_ingredient_set))
        query_coverage = min(1.0, matched_count / len(user_ingredient_set)) if user_ingredient_set else 0.0
        return (
            -matched_count,
            -query_coverage,
            -similarity_scores.get(recipe.id, 0.0),
            -best_title_relevance_score(recipe, ingredients_text, normalized_input),
            recipe.cooking_time or 0,
            recipe.title.lower(),
        )

    matches.sort(key=sort_key)


def sort_similar_matches(matches, sort_key):
    if sort_key == "title_asc":
        matches.sort(key=lambda item: (item["recipe"].title.lower(), -item["relevance_score"], item["missing_count"]))
        return

    if sort_key == "title_desc":
        matches.sort(key=lambda item: (-item["relevance_score"], item["missing_count"]))
        matches.sort(key=lambda item: item["recipe"].title.lower(), reverse=True)
        return

    if sort_key == "time_asc":
        matches.sort(
            key=lambda item: (
                item["recipe"].cooking_time or 0,
                -item["relevance_score"],
                item["missing_count"],
                item["recipe"].title.lower(),
            )
        )
        return

    if sort_key == "time_desc":
        matches.sort(
            key=lambda item: (
                -(item["recipe"].cooking_time or 0),
                -item["relevance_score"],
                item["missing_count"],
                item["recipe"].title.lower(),
            )
        )
        return

    matches.sort(
        key=lambda item: (
            item["missing_count"],
            -item.get("relevance_value", item["relevance_score"]),
            -item["match_count"],
            -item["match_ratio"],
            -item["score"],
            item["recipe"].title.lower(),
        )
    )


def relevance_value(match_ratio, query_coverage, similarity_score, missing_count, max_missing, title_score=0.0):
    completeness_score = 1 - (missing_count / max_missing) if max_missing else 0
    weighted_score = (
        (completeness_score * 0.85)
        + (match_ratio * 0.10)
        + (query_coverage * 0.03)
        + (similarity_score * 0.01)
        + (title_score * 0.01)
    )
    return max(0, min(1, weighted_score)) * 100


def get_strict_recommendations(ingredients_text, page, per_page, diet="", difficulty=""):
    user_ingredients, normalized_input = parse_ingredient_query(ingredients_text)
    user_ingredient_set = entered_user_ingredient_set(user_ingredients)
    matches = []
    seen_recipes = set()

    if user_ingredients:
        query = Recipe.query.order_by(Recipe.id.asc())
        if diet:
            query = query.filter(Recipe.diet_type == diet)
        if difficulty:
            query = query.filter(Recipe.difficulty == difficulty)

        for recipe in query.all():
            recipe_key = (recipe.title.casefold(), frozenset(recipe.ingredient_list()))
            if recipe_key in seen_recipes:
                continue

            recipe_required = required_recipe_ingredients(recipe)
            if not recipe_required:
                continue
            if not missing_recipe_ingredients(recipe_required, user_ingredient_set):
                matches.append(recipe)
                seen_recipes.add(recipe_key)

    sort_strict_matches(matches, user_ingredients, ingredients_text, normalized_input)
    return {
        "ingredients": user_ingredients,
        "ingredients_text": normalized_input,
        "strict": paginate_list(matches, page, per_page),
    }


def get_similar_recommendations(ingredients_text, filters, page, per_page, max_missing=5):
    user_ingredients, normalized_input = parse_ingredient_query(ingredients_text)
    user_ingredient_set = entered_user_ingredient_set(user_ingredients)

    if not user_ingredients:
        return {
            "ingredients": [],
            "ingredients_text": normalized_input,
            "similar": paginate_list([], page, per_page),
        }

    recipes = apply_similar_filters(filters).all()
    similarity_scores = score_recipes_by_similarity(user_ingredients)
    candidates = []
    seen_recipes = set()

    for recipe in recipes:
        recipe_key = (recipe.title.casefold(), frozenset(recipe.ingredient_list()))
        if recipe_key in seen_recipes:
            continue

        recipe_ingredients = required_recipe_ingredients(recipe)
        title_score = best_title_relevance_score(recipe, ingredients_text, normalized_input)
        is_title_match = title_score >= TITLE_MATCH_THRESHOLD

        missing = missing_recipe_ingredients(recipe_ingredients, user_ingredient_set)
        if not missing:
            continue

        matched = matched_recipe_ingredients(recipe_ingredients, user_ingredient_set)

        if not matched and not is_title_match:
            continue

        required_count = len(recipe_ingredients)
        match_count = len(matched)
        match_ratio = match_count / required_count if required_count else 0.0
        missing_count = len(missing)
        similarity_score = similarity_scores.get(recipe.id, 0.0)
        query_coverage = min(1.0, match_count / len(user_ingredient_set)) if user_ingredient_set else 0.0
        is_complete_query_match = len(user_ingredient_set) <= 4 and query_coverage >= 1.0

        if not 1 <= missing_count <= max_missing:
            continue

        is_strong_match = (
            is_title_match
            or is_complete_query_match
            or match_count >= MIN_SIMILAR_MATCH_COUNT
            or match_ratio >= MIN_SIMILAR_MATCH_RATIO
        )
        is_fallback_match = match_count >= 1 and missing_count <= 2
        if not is_strong_match and not is_fallback_match:
            continue

        relevance_display_value = relevance_value(
            match_ratio,
            query_coverage,
            similarity_score,
            missing_count,
            max_missing,
            title_score,
        )
        relevance_score = round(relevance_display_value, 6)

        candidates.append(
            {
                "recipe": recipe,
                "missing": missing,
                "matched": matched,
                "score": similarity_score,
                "match_count": match_count,
                "match_ratio": match_ratio,
                "missing_count": missing_count,
                "required_count": required_count,
                "relevance_score": relevance_score,
                "relevance_value": relevance_score,
                "relevance_percent": round(relevance_display_value),
                "is_fallback_match": not is_strong_match,
            }
        )
        seen_recipes.add(recipe_key)

    strong_matches = [item for item in candidates if not item["is_fallback_match"]]
    matches = strong_matches or candidates
    sort_similar_matches(matches, filters["sort"])
    return {
        "ingredients": user_ingredients,
        "ingredients_text": normalized_input,
        "similar": paginate_list(matches, page, per_page),
    }
