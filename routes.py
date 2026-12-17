import secrets
from hashlib import sha256
from time import time
from urllib.parse import urlsplit

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import check_password_hash, generate_password_hash

from extensions import db
from models.favorite import Favorite
from models.recipe import MAX_RECIPE_ID, Recipe
from models.user import User
from models.auth_attempt import AuthAttempt
from models.auth_quota import AuthQuota
from models.login_session import LoginSession, session_digest, revoke_user_sessions
from services.recipe_service import (
    DIET_OPTIONS,
    DIFFICULTY_OPTIONS,
    SIMILAR_SORT_OPTIONS,
    entered_user_ingredient_set,
    get_filter_options,
    get_similar_recommendations,
    get_strict_recommendations,
    parse_ingredient_query,
)
from utils.pagination import paginate_query
from utils.validators import (
    get_positive_int,
    is_valid_email,
    is_valid_username,
    is_safe_input,
    sanitize_choice,
    validate_password,
)

MAX_INGREDIENT_INPUT_LENGTH = 1000
MAX_PASSWORD_INPUT_LENGTH = 256
MAX_SAVE_RECIPE_ID_LENGTH = len(str(MAX_RECIPE_ID))
MIN_SEARCH_INGREDIENTS = 3
DUMMY_PASSWORD_HASH = generate_password_hash(secrets.token_urlsafe(32))
INVALID_INGREDIENT_INPUT_MESSAGE = (
    "Invalid input: ingredients list must be under 1000 characters and cannot contain '<' or '>'."
)
MIN_SEARCH_INGREDIENTS_MESSAGE = (
    "Enter at least 3 valid ingredients besides salt, sugar, or water to see recommendations."
)


def current_similar_filters():
    return {
        "diet": sanitize_choice(request.args.get("diet"), DIET_OPTIONS),
        "difficulty": sanitize_choice(request.args.get("difficulty"), DIFFICULTY_OPTIONS),
        "sort": sanitize_choice(request.args.get("sort"), SIMILAR_SORT_OPTIONS) or "relevance",
    }


def _safe_local_path_from_parsed_url(parsed):
    path_is_local = (
        parsed.path.startswith("/")
        and not parsed.path.startswith("//")
        and "\\" not in parsed.path
    )
    path_is_safe = is_safe_input(parsed.path, max_length=2048)
    query_is_safe = is_safe_input(parsed.query, max_length=1200) and "<" not in parsed.query and ">" not in parsed.query
    if not path_is_local or not path_is_safe or not query_is_safe:
        return ""

    target = parsed.path
    if parsed.query:
        target = f"{target}?{parsed.query}"
    return target


def get_safe_redirect_target(default_endpoint, **values):
    referrer = request.referrer
    if referrer:
        try:
            parsed = urlsplit(referrer)
        except ValueError:
            return url_for(default_endpoint, **values)
        if parsed.scheme in {"http", "https"} and parsed.netloc == request.host:
            target = _safe_local_path_from_parsed_url(parsed)
            if target:
                return target

    return url_for(default_endpoint, **values)


def get_safe_return_path(value):
    if not value:
        return ""

    try:
        parsed = urlsplit(value)
    except ValueError:
        return ""
    if parsed.scheme or parsed.netloc:
        return ""

    return _safe_local_path_from_parsed_url(parsed)


def favorite_return_target():
    return get_safe_return_path(request.form.get("next")) or get_safe_redirect_target("favorites")


def get_favorite_recipe_ids(recipe_ids):
    if not recipe_ids or not current_user.is_authenticated:
        return set()

    return {
        recipe_id
        for (recipe_id,) in db.session.query(Favorite.recipe_id)
        .filter(Favorite.user_id == current_user.id, Favorite.recipe_id.in_(recipe_ids))
        .all()
    }


def flash_errors(errors):
    for error in errors:
        flash(error, "danger")


def create_login_session(user, security_tools, verified_password_hash):
    password_changed = session.get("password_changed_user_id") == user.id
    token = secrets.token_urlsafe(32)
    LoginSession.query.filter(LoginSession.expires_at <= time()).delete(synchronize_session=False)
    db.session.add(LoginSession(
        token_hash=session_digest(token), user_id=user.id,
        credential_digest=sha256(verified_password_hash.encode()).hexdigest(),
        expires_at=time() + current_app.permanent_session_lifetime.total_seconds(),
    ))
    db.session.commit()
    session.clear()
    if password_changed:
        session["account_password_changed"] = True
    login_user(user)
    session["login_token"] = token
    session.permanent = True
    security_tools["rotate_csrf_token"]()


def auto_save_recipe_after_login(form):
    save_recipe_id = form.get("save_recipe", "").strip()
    next_url = get_safe_return_path(form.get("next", "").strip())
    if (
        not save_recipe_id
        or len(save_recipe_id) > MAX_SAVE_RECIPE_ID_LENGTH
        or not save_recipe_id.isdigit()
    ):
        return next_url or url_for("dashboard")
    try:
        recipe_id = int(save_recipe_id)
    except ValueError:
        return next_url or url_for("dashboard")
    if not 1 <= recipe_id <= MAX_RECIPE_ID:
        return next_url or url_for("dashboard")
    recipe = db.session.get(Recipe, recipe_id)
    if recipe is None:
        return next_url or url_for("dashboard")
    exists = Favorite.query.filter_by(user_id=current_user.id, recipe_id=recipe_id).first()
    if exists:
        flash(f"{recipe.title} is already saved to your favorites.", "info")
    else:
        db.session.add(Favorite(user_id=current_user.id, recipe_id=recipe_id))
        try:
            db.session.commit()
            flash(f"{recipe.title} was saved to favorites.", "success")
        except IntegrityError:
            db.session.rollback()
            flash("This recipe is already in your favorites.", "info")
    return next_url or url_for("dashboard")


def get_validated_ingredients(source):
    ingredients_input = (source.get("ingredients") or "").strip()
    if not is_safe_input(ingredients_input, max_length=MAX_INGREDIENT_INPUT_LENGTH) or "<" in ingredients_input or ">" in ingredients_input:
        return None
    return ingredients_input


def validate_search_request(
    source,
    empty_message="Enter at least one ingredient to see recommendations.",
    no_valid_message="Please enter at least one valid ingredient to get suggestions.",
):
    ingredients_input = get_validated_ingredients(source)
    if ingredients_input is None:
        flash(INVALID_INGREDIENT_INPUT_MESSAGE, "warning")
        return None

    if not ingredients_input:
        flash(empty_message, "warning")
        return None

    normalized_ingredients, ingredients_text = parse_ingredient_query(ingredients_input, known_only=True)
    if not normalized_ingredients:
        flash(no_valid_message, "warning")
        return None

    if len(entered_user_ingredient_set(normalized_ingredients)) < MIN_SEARCH_INGREDIENTS:
        flash(MIN_SEARCH_INGREDIENTS_MESSAGE, "warning")
        return None

    # Normalization can expand aliases and add spaces between items. Keep
    # generated links within the same input limit as the original submission.
    if len(ingredients_text) > MAX_INGREDIENT_INPUT_LENGTH:
        ingredients_text = ",".join(normalized_ingredients)
        if len(ingredients_text) > MAX_INGREDIENT_INPUT_LENGTH:
            flash("Please shorten your ingredient list and try again.", "warning")
            return None
    return ingredients_text


def get_pagination_args():
    page = get_positive_int(request.args.get("page"), default=1, maximum=999)
    per_page = get_positive_int(
        request.args.get("per_page"),
        default=current_app.config["RESULTS_PER_PAGE"],
        maximum=current_app.config["MAX_PER_PAGE"],
    )
    return page, per_page


def register_routes(app):
    @app.route("/healthz", methods=["GET"])
    def healthz():
        return "OK", 200

    @app.route("/", methods=["GET"])
    def landing():
        return redirect(url_for("dashboard"))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            security_tools = current_app.extensions["security_tools"]
            username = " ".join((request.form.get("username") or "").strip().split())
            password = request.form.get("password") or ""
            rate_limit_key = username.casefold()

            if security_tools["is_auth_rate_limited"](rate_limit_key):
                flash("Too many login attempts. Please wait a minute and try again.", "danger")
                abort(429, description="Too many login attempts. Please wait a minute and try again.")

            if (
                not is_safe_input(username, max_length=30, allow_path_separators=False)
                or not is_valid_username(username)
                or len(password) > MAX_PASSWORD_INPUT_LENGTH
            ):
                security_tools["record_auth_failure"]()
                flash("Invalid username or password.", "danger")
                return render_template(
                    "login_v2.html",
                    title="Login",
                    save_recipe=request.form.get("save_recipe", ""),
                    next_url=request.form.get("next", ""),
                )

            user = User.query.filter(User.name.collate("NOCASE") == username).first()
            password_matches = (
                user.check_password(password)
                if user
                else check_password_hash(DUMMY_PASSWORD_HASH, password)
            )
            if user and password_matches:
                verified_password_hash = user.password_hash
                # Clear failures and create the session in the same write transaction.
                security_tools["clear_auth_failures"](rate_limit_key)
                stored_hash = db.session.scalar(
                    db.select(User.password_hash).where(User.id == user.id)
                )
                if stored_hash == verified_password_hash:
                    create_login_session(user, security_tools, verified_password_hash)
                    security_tools["log_security_event"]("login_success", user_id=user.id)
                    flash(f"Welcome, {user.username}", "success")
                    return redirect(auto_save_recipe_after_login(request.form))
                db.session.rollback()

            security_tools["record_auth_failure"]()
            flash("Invalid username or password.", "danger")

        return render_template("login_v2.html", title="Login",
            save_recipe=request.values.get("save_recipe", ""),
            next_url=get_safe_return_path(request.values.get("next", "")))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if current_user.is_authenticated:
            return redirect(url_for("dashboard"))

        if request.method == "POST":
            security_tools = current_app.extensions["security_tools"]
            username = " ".join((request.form.get("username") or "").strip().split())
            email = (request.form.get("email") or "").strip().lower()
            password = request.form.get("password") or ""
            confirm_password = request.form.get("confirm_password") or ""

            if security_tools["is_auth_rate_limited"](email):
                flash("Too many registration attempts. Please wait a minute and try again.", "danger")
                abort(429, description="Too many registration attempts. Please wait a minute and try again.")

            errors = []

            if (
                not is_safe_input(username, max_length=30, allow_path_separators=False)
                or not is_valid_username(username)
            ):
                errors.append("Username must be 3 to 30 characters and may contain letters, numbers, dots, hyphens, or underscores.")

            if not is_valid_email(email):
                errors.append("Please enter a valid email address.")
            elif not is_safe_input(email, max_length=254, allow_path_separators=False):
                errors.append("Please enter a valid email address.")

            errors.extend(validate_password(password))

            if password != confirm_password:
                errors.append("Password confirmation does not match.")

            if not errors and User.query.filter(db.or_(
                User.email.collate("NOCASE") == email,
                User.name.collate("NOCASE") == username,
            )).first():
                errors.append("That username or email is already in use.")

            if errors:
                security_tools["record_auth_failure"]()
                flash_errors(errors)
                return render_template("register_v2.html", title="Register",
                    save_recipe=request.form.get("save_recipe", ""),
                    next_url=request.form.get("next", ""))

            user = User(name=username, email=email)
            user.set_password(password)
            password_hash = user.password_hash
            db.session.add(user)
            try:
                # Commit the account and its initial session together.
                db.session.flush()
            except IntegrityError:
                db.session.rollback()
                flash("That username or email is already in use.", "danger")
                return render_template("register_v2.html", title="Register",
                    save_recipe=request.form.get("save_recipe", ""),
                    next_url=request.form.get("next", ""))
            create_login_session(user, security_tools, password_hash)
            security_tools["log_security_event"]("registration_success", user_id=user.id)
            flash("Account created successfully!", "success")
            return redirect(auto_save_recipe_after_login(request.form))

        return render_template("register_v2.html", title="Register",
            save_recipe=request.args.get("save_recipe", ""),
            next_url=request.args.get("next", ""))

    @app.route("/dashboard", methods=["GET", "POST"])
    def dashboard():
        if request.method == "POST":
            ingredients_input = validate_search_request(
                request.form,
                empty_message="Enter at least one valid ingredient to see recommendations.",
                no_valid_message="Enter at least one valid ingredient to see recommendations.",
            )
            if ingredients_input is None:
                return redirect(url_for("dashboard"))

            return redirect(url_for("recommendations", ingredients=ingredients_input))

        return render_template("dashboard_home.html", title="Dashboard")

    @app.route("/recommendations", methods=["GET"])
    def recommendations():
        ingredients_input = validate_search_request(request.args)
        if ingredients_input is None:
            return redirect(url_for("dashboard"))

        page, per_page = get_pagination_args()
        diet = sanitize_choice(request.args.get("diet"), DIET_OPTIONS)
        difficulty = sanitize_choice(request.args.get("difficulty"), DIFFICULTY_OPTIONS)

        recommendation_data = get_strict_recommendations(
            ingredients_input, page=page, per_page=per_page,
            diet=diet, difficulty=difficulty,
        )
        recipe_ids = {recipe.id for recipe in recommendation_data["strict"].items}
        favorite_recipe_ids = get_favorite_recipe_ids(recipe_ids)

        return render_template(
            "recommendations.html",
            title="Recommendations",
            strict_pagination=recommendation_data["strict"],
            ingredients=recommendation_data["ingredients"],
            ingredients_text=ingredients_input,
            favorite_recipe_ids=favorite_recipe_ids,
            per_page=per_page,
            filters={"diet": diet, "difficulty": difficulty},
            filter_options=get_filter_options(),
        )

    @app.route("/similar", methods=["GET"])
    def similar_recipes_page():
        ingredients_input = validate_search_request(request.args)
        if ingredients_input is None:
            return redirect(url_for("dashboard"))

        filters = current_similar_filters()
        page, per_page = get_pagination_args()

        recommendation_data = get_similar_recommendations(
            ingredients_input,
            filters,
            page=page,
            per_page=per_page,
            max_missing=5,
        )

        recipe_ids = {item["recipe"].id for item in recommendation_data["similar"].items}
        favorite_recipe_ids = get_favorite_recipe_ids(recipe_ids)

        return render_template(
            "similar_recipes.html",
            title="Similar Recipes",
            filters=filters,
            filter_options=get_filter_options(),
            similar_pagination=recommendation_data["similar"],
            ingredients=recommendation_data["ingredients"],
            ingredients_text=ingredients_input,
            favorite_recipe_ids=favorite_recipe_ids,
            per_page=per_page,
        )

    @app.route("/favorites", methods=["GET"])
    @login_required
    def favorites():
        page, per_page = get_pagination_args()
        diet = sanitize_choice(request.args.get("diet"), DIET_OPTIONS)
        difficulty = sanitize_choice(request.args.get("difficulty"), DIFFICULTY_OPTIONS)

        favorite_recipes = (
            Recipe.query.join(Favorite, Favorite.recipe_id == Recipe.id)
            .filter(Favorite.user_id == current_user.id)
        )
        if diet:
            favorite_recipes = favorite_recipes.filter(Recipe.diet_type == diet)
        if difficulty:
            favorite_recipes = favorite_recipes.filter(Recipe.difficulty == difficulty)

        favorite_recipes = favorite_recipes.order_by(Recipe.title.asc(), Recipe.id.asc())
        favorites_pagination = paginate_query(favorite_recipes, page, per_page)

        return render_template(
            "favorite_list.html",
            title="Favorites",
            favorites_pagination=favorites_pagination,
            per_page=per_page,
            filters={"diet": diet, "difficulty": difficulty},
            filter_options=get_filter_options(),
        )

    @app.route("/favorite/<int:recipe_id>", methods=["POST"])
    @login_required
    def favorite(recipe_id):
        recipe = db.session.get(Recipe, recipe_id)
        if recipe is None:
            abort(404)

        exists = Favorite.query.filter_by(user_id=current_user.id, recipe_id=recipe_id).first()
        if exists:
            db.session.delete(exists)
            db.session.commit()
            flash(f"{recipe.title} was removed from favorites.", "success")
        else:
            db.session.add(Favorite(user_id=current_user.id, recipe_id=recipe_id))
            try:
                db.session.commit()
                flash(f"{recipe.title} was saved to favorites.", "success")
            except IntegrityError:
                db.session.rollback()
                flash("This recipe is already in your favorites.", "info")

        return redirect(favorite_return_target())

    @app.route("/favorite/<int:recipe_id>/remove", methods=["POST"])
    @login_required
    def remove_favorite(recipe_id):
        favorite_item = Favorite.query.filter_by(user_id=current_user.id, recipe_id=recipe_id).first()
        if favorite_item is None:
            flash("Favorite recipe not found.", "warning")
            return redirect(url_for("favorites"))

        db.session.delete(favorite_item)
        db.session.commit()
        flash("Recipe removed from favorites.", "success")
        return redirect(favorite_return_target())

    @app.route("/recipe/<int:recipe_id>")
    def recipe_detail(recipe_id):
        recipe = db.get_or_404(Recipe, recipe_id)
        is_favorite = (
            current_user.is_authenticated
            and Favorite.query.filter_by(user_id=current_user.id, recipe_id=recipe.id).first() is not None
        )
        return render_template(
            "recipe_view.html",
            title=recipe.title,
            recipe=recipe,
            is_favorite=is_favorite,
            back_url=get_safe_return_path(request.args.get("next")) or get_safe_redirect_target("dashboard"),
        )

    @app.route("/account", methods=["GET"])
    @login_required
    def account():
        if session.pop("account_password_changed", False):
            flash("Password changed. Please log in again on each device.", "success")
        return render_template("account.html", title="My Account")

    @app.route("/account/password", methods=["GET", "POST"])
    @login_required
    def change_password():
        if request.method != "POST":
            return redirect(url_for("account"))
        security_tools = current_app.extensions["security_tools"]
        key = str(current_user.id)
        if security_tools["is_auth_rate_limited"](key):
            abort(429)
        current_password = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm_password = request.form.get("confirm_password", "")
        errors = {"new_password": validate_password(new_password)}
        if not current_password:
            errors["current_password"] = ["Enter your current password."]
        elif len(current_password) > MAX_PASSWORD_INPUT_LENGTH or not current_user.check_password(current_password):
            errors["current_password"] = ["Current password is incorrect."]
        if not confirm_password:
            errors["confirm_password"] = ["Confirm your new password."]
        elif new_password != confirm_password:
            errors["confirm_password"] = ["Passwords do not match."]
        if new_password and new_password == current_password:
            errors["new_password"].append("New password must be different from your current password.")
        if any(errors.values()):
            security_tools["record_auth_failure"]()
            return render_template("account.html", title="My Account", password_errors=errors)
        user_id = current_user.id
        security_tools["clear_auth_failures"]()
        updated = User.query.filter_by(
            id=user_id, password_hash=current_user.password_hash,
        ).update({User.password_hash: generate_password_hash(new_password)}, synchronize_session=False)
        if updated != 1:
            db.session.rollback()
            session.clear()
            logout_user()
            flash("Your account changed. Please log in again to change your password.", "warning")
            return redirect(url_for("login"))
        revoke_user_sessions(user_id)
        db.session.commit()
        security_tools["log_security_event"]("password_changed", user_id=user_id)
        session.clear()
        logout_user()
        session["password_changed_user_id"] = user_id
        flash("Please log in with your new password.", "info")
        return redirect(url_for("login", next=url_for("account")))

    @app.route("/account/delete", methods=["POST"])
    @login_required
    def delete_account():
        security_tools = current_app.extensions["security_tools"]
        user_id = current_user.id
        key = str(user_id)
        if security_tools["is_auth_rate_limited"](key):
            abort(429)
        password = request.form.get("current_password", "")
        if (
            request.form.get("confirm_delete") != "yes"
            or len(password) > MAX_PASSWORD_INPUT_LENGTH
            or not current_user.check_password(password)
        ):
            security_tools["record_auth_failure"]()
            flash("Unable to delete your account. Check your password and confirm the deletion.", "danger")
            return render_template("account.html", title="My Account", delete_error=True), 400

        email = current_user.email
        verified_hash = current_user.password_hash
        # The password was valid even if the subsequent deletion rolls back.
        security_tools["clear_auth_failures"]()
        db.session.commit()
        identities = (
            ("login", current_user.username),
            ("register", email),
            ("recover_account", email),  # Counters left by older installations.
            ("change_password", key),
            ("delete_account", key),
        )
        account_keys = [
            security_tools["auth_account_lockout_key"](identity, endpoint=endpoint)
            for endpoint, identity in identities
        ]
        try:
            Favorite.query.filter_by(user_id=user_id).delete(synchronize_session=False)
            revoke_user_sessions(user_id)
            # Remove account-specific counters, preserving shared IP protections.
            for model in (AuthAttempt, AuthQuota):
                model.query.filter(model.key.in_(account_keys)).delete(synchronize_session=False)
            deleted = User.query.filter_by(id=user_id, password_hash=verified_hash).delete(
                synchronize_session=False,
            )
            if deleted != 1:
                db.session.rollback()
                abort(409)
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            security_tools["log_security_event"]("account_deletion_failed")
            flash("Unable to delete your account right now. Please try again later.", "danger")
            return render_template("account.html", title="My Account", delete_error=True), 500

        security_tools["log_security_event"]("account_deleted")
        session.clear()
        # Keep Flask-Login's remember-cookie removal marker after clearing data.
        logout_user()
        flash("Account deleted successfully.", "success")
        return redirect(url_for("dashboard"))

    @app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        digest = session_digest(session.get("login_token"))
        LoginSession.query.filter_by(token_hash=digest).delete(synchronize_session=False)
        db.session.commit()
        current_app.extensions["security_tools"]["log_security_event"]("logout", user_id=current_user.id)
        session.clear()
        logout_user()
        flash("You have been logged out successfully.", "success")
        return redirect(url_for("login"))
