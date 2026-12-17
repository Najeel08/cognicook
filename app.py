import os
import secrets
import sqlite3
from contextlib import closing
from hashlib import sha256
from hmac import new as hmac_new
from ipaddress import ip_address
from pathlib import Path
from time import time
from urllib.parse import urlencode

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from sqlalchemy import event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from werkzeug.exceptions import SecurityError

from config import Config, REVOKED_SECRET_DIGESTS
from extensions import db, login_manager
from models.auth_attempt import AuthAttempt
from models.auth_quota import AuthQuota
from models.recipe import MAX_RECIPE_ID
from utils.ingredient_cleaner import normalize_ingredient_text
from utils.validators import is_safe_input

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
ALLOWED_QUERY_PARAMS_BY_ENDPOINT = {
    "landing": set(),
    "healthz": set(),
    "login": {"save_recipe", "next"},
    "register": {"save_recipe", "next"},
    "dashboard": set(),
    "static": {"v"},
    "recommendations": {"ingredients", "diet", "difficulty", "page", "per_page"},
    "similar_recipes_page": {"ingredients", "diet", "difficulty", "sort", "page", "per_page"},
    "favorites": {"diet", "difficulty", "page", "per_page"},
    "favorite": set(),
    "remove_favorite": set(),
    "recipe_detail": {"next"},
    "logout": set(),
}
QUERY_PARAM_MAX_LENGTHS = {
    "ingredients": 1000,
    "page": 6,
    "per_page": 3,
    "diet": 20,
    "difficulty": 20,
    "sort": 30,
    "next": 1200,
    "save_recipe": len(str(MAX_RECIPE_ID)),
}


@event.listens_for(Engine, "connect")
def configure_sqlite_connection(dbapi_connection, connection_record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


def sqlite_file_is_usable(path):
    if not path.exists():
        return True
    if path.stat().st_size == 0:
        return False

    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as connection:
            connection.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
            return connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    except sqlite3.Error:
        return False


def prepare_database_file(app):
    database_file = app.config.get("DATABASE_FILE")
    if not database_file:
        return

    database_path = Path(database_file)
    database_path.parent.mkdir(parents=True, exist_ok=True)

    if database_path.exists() and not sqlite_file_is_usable(database_path):
        raise RuntimeError("Database integrity check failed. Restore a verified backup before starting CogniCook.")


def ensure_recipe_schema():
    inspector = inspect(db.engine)
    if not inspector.has_table("recipe"):
        return

    column_names = {column["name"] for column in inspector.get_columns("recipe")}
    with db.engine.begin() as connection:
        # Keep existing SQLite databases compatible until the project adopts migrations.
        if "source_id" not in column_names:
            connection.execute(text("ALTER TABLE recipe ADD COLUMN source_id VARCHAR(100)"))
        connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_recipe_source_id ON recipe (source_id)"))
        connection.execute(text(
            "INSERT INTO recipe_sequence (id, high_water) VALUES (1, (SELECT COALESCE(MAX(id), 0) FROM recipe)) "
            "ON CONFLICT(id) DO UPDATE SET high_water = MAX(recipe_sequence.high_water, excluded.high_water)"
        ))
        if "cleaned_ingredients" not in column_names:
            connection.execute(
                text("ALTER TABLE recipe ADD COLUMN cleaned_ingredients TEXT NOT NULL DEFAULT ''")
            )

        if "ingredient_measurements" not in column_names:
            connection.execute(text("ALTER TABLE recipe ADD COLUMN ingredient_measurements TEXT"))

        rows = connection.execute(
            text(
                "SELECT id, ingredients FROM recipe "
                "WHERE cleaned_ingredients IS NULL OR cleaned_ingredients = ''"
            )
        ).mappings()
        for row in rows:
            connection.execute(
                text("UPDATE recipe SET cleaned_ingredients = :cleaned_ingredients WHERE id = :recipe_id"),
                {
                    "cleaned_ingredients": normalize_ingredient_text(row["ingredients"]),
                    "recipe_id": row["id"],
                },
            )


def ensure_user_schema(app):
    inspector = inspect(db.engine)
    if not inspector.has_table("user"):
        return

    with db.engine.begin() as connection:
        duplicate = connection.execute(
            text(
                "SELECT lower(name) AS normalized_name, COUNT(*) AS total "
                "FROM user GROUP BY lower(name) HAVING COUNT(*) > 1 LIMIT 1"
            )
        ).first()
        if duplicate:
            app.logger.warning(
                "Case-insensitive username uniqueness could not be enforced because duplicate usernames already exist."
            )
            return

        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_name_nocase "
                "ON user (name COLLATE NOCASE)"
            )
        )


def ensure_user_email_schema(app):
    inspector = inspect(db.engine)
    if not inspector.has_table("user"):
        return

    with db.engine.begin() as connection:
        duplicate = connection.execute(
            text(
                "SELECT lower(email) AS normalized_email, COUNT(*) AS total "
                "FROM user GROUP BY lower(email) HAVING COUNT(*) > 1 LIMIT 1"
            )
        ).first()
        if duplicate:
            app.logger.warning(
                "Case-insensitive email uniqueness could not be enforced because duplicate email addresses already exist."
            )
            return

        connection.execute(
            text(
                "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_email_nocase "
                "ON user (email COLLATE NOCASE)"
            )
        )


def ensure_operational_indexes():
    inspector = inspect(db.engine)

    with db.engine.begin() as connection:
        if inspector.has_table("login_session"):
            columns = {column["name"] for column in inspector.get_columns("login_session")}
            if "credential_digest" not in columns:
                connection.execute(text("ALTER TABLE login_session ADD COLUMN credential_digest VARCHAR(64) NOT NULL DEFAULT ''"))
        if inspector.has_table("auth_attempt"):
            connection.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_auth_attempt_key_attempted_at "
                "ON auth_attempt (key, attempted_at)"
            ))
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_auth_attempt_attempted_at "
                    "ON auth_attempt (attempted_at)"
                )
            )
        if inspector.has_table("favorite"):
            connection.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_favorite_recipe_id "
                    "ON favorite (recipe_id)"
                )
            )


def remove_retired_search_activity_schema():
    if not inspect(db.engine).has_table("search_activity"):
        return

    with db.engine.begin() as connection:
        connection.execute(text("DROP TABLE search_activity"))


class CogniCookFlask(Flask):
    def log_exception(self, exc_info):
        # Flask otherwise logs an exception before the 500 handler can redact it.
        self.logger.error("unhandled_error endpoint=%s method=%s error_type=%s",
            request.endpoint, request.method, exc_info[0].__name__)


def create_app(config_object=Config):
    app = CogniCookFlask(__name__)
    app.config.from_object(config_object)
    os.makedirs(app.instance_path, exist_ok=True)
    if sha256(str(app.config.get("SECRET_KEY") or "").encode()).hexdigest() in REVOKED_SECRET_DIGESTS:
        raise RuntimeError("The configured session key was exposed. Configure a new SECRET_KEY.")

    if app.config.get("REQUIRE_SECRET_KEY_FROM_ENV") and not app.config.get("SECRET_KEY_FROM_ENV"):
        raise RuntimeError("SECRET_KEY must be provided via the environment in production.")
    if app.config.get("IS_PRODUCTION"):
        if app.debug:
            raise RuntimeError("DEBUG must be disabled in production.")
        if len(str(app.config.get("SECRET_KEY") or "").strip()) < 32:
            raise RuntimeError("SECRET_KEY must be at least 32 characters in production.")
        if not app.config.get("SESSION_COOKIE_SECURE"):
            raise RuntimeError("SESSION_COOKIE_SECURE must be enabled in production.")
        trusted_hosts = app.config.get("TRUSTED_HOSTS") or []
        if not trusted_hosts or "*" in trusted_hosts:
            raise RuntimeError("COGNICOOK_TRUSTED_HOSTS must contain explicit production hostnames.")

    prepare_database_file(app)

    engine_options = dict(app.config.get("SQLALCHEMY_ENGINE_OPTIONS", {}))
    engine_options["hide_parameters"] = True
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = engine_options
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.session_protection = "strong"

    asset_versions = {}

    def static_asset_version(filename):
        static_root = Path(app.static_folder).resolve()
        asset_path = (static_root / str(filename)).resolve()
        if not asset_path.is_relative_to(static_root):
            return None

        try:
            stat = asset_path.stat()
            fingerprint = (stat.st_mtime_ns, stat.st_size)
            cached = asset_versions.get(asset_path)
            if not cached or cached[0] != fingerprint:
                digest = sha256(asset_path.read_bytes()).hexdigest()[:12]
                cached = (fingerprint, digest)
                asset_versions[asset_path] = cached
        except OSError:
            return None

        return cached[1]

    def static_asset_url(filename):
        return url_for("static", filename=filename, v=static_asset_version(filename))

    @login_manager.unauthorized_handler
    def handle_unauthorized():
        flash("Please log in to continue.", "warning")
        return redirect(url_for("login"))

    def generate_csrf_token():
        token = session.get("_csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token

    def rotate_csrf_token():
        session["_csrf_token"] = secrets.token_urlsafe(32)
        return session["_csrf_token"]

    def allowed_query_params_for_current_endpoint():
        return ALLOWED_QUERY_PARAMS_BY_ENDPOINT.get(request.endpoint, set())

    def query_param_is_safe(key, value):
        max_length = QUERY_PARAM_MAX_LENGTHS.get(key, 120)
        return "<" not in str(value) and ">" not in str(value) and is_safe_input(value, max_length=max_length)

    def query_string(**updates):
        allowed_params = allowed_query_params_for_current_endpoint()
        args = {}
        for key, value in request.args.items():
            if key not in allowed_params:
                continue
            if query_param_is_safe(key, value):
                args[key] = value

        for key, value in updates.items():
            if key not in allowed_params:
                continue
            if value in (None, "", False):
                args.pop(key, None)
            elif query_param_is_safe(key, value):
                args[key] = value
        return urlencode(args)

    def query_string_for(key, value):
        return query_string(**{key: value})

    def auth_rate_limit_ip():
        client_ip = request.remote_addr or "unknown"
        if not app.config.get("AUTH_RATE_LIMIT_TRUST_PROXY_HEADERS"):
            return client_ip

        trusted_proxies = app.config.get("AUTH_RATE_LIMIT_TRUSTED_PROXIES", set())
        if client_ip not in trusted_proxies:
            return client_ip

        forwarded_for = request.headers.get("X-Forwarded-For", "")
        for address in reversed(forwarded_for.split(",")):
            try:
                forwarded_ip = str(ip_address(address.strip()))
            except ValueError:
                return client_ip
            if forwarded_ip not in trusted_proxies:
                return forwarded_ip
        return client_ip

    def auth_rate_limit_key():
        return f"{request.endpoint}:{auth_rate_limit_ip()}"

    def log_security_event(event, **details):
        app.logger.warning(
            "security_event=%s remote_addr=%s endpoint=%s method=%s details=%s",
            event,
            request.remote_addr,
            request.endpoint,
            request.method,
            details,
        )

    def auth_account_lockout_key(identity, *, endpoint=None):
        normalized = (identity or "").strip().lower()
        if not normalized:
            return None
        secret_key = str(app.config["SECRET_KEY"]).encode("utf-8")
        digest = hmac_new(secret_key, normalized.encode("utf-8"), "sha256").hexdigest()
        return f"{endpoint or request.endpoint}:account:{digest}"

    def prune_auth_attempts(key=None, window_seconds=None):
        cutoff = time() - (window_seconds or app.config.get("AUTH_RATE_LIMIT_WINDOW_SECONDS", 60))
        query = db.session.query(AuthAttempt).filter(AuthAttempt.attempted_at < cutoff)
        if key is not None:
            query = query.filter(AuthAttempt.key == key)
        query.delete(synchronize_session=False)

    def is_auth_rate_limited(email=None):
        ip_window = max(1, app.config.get("AUTH_RATE_LIMIT_WINDOW_SECONDS", 60))
        account_window = max(1, app.config.get("AUTH_ACCOUNT_LOCKOUT_WINDOW_SECONDS", 900))
        account_key = auth_account_lockout_key(email)
        if request.endpoint == "register":
            now = int(time())
            limits = [(auth_rate_limit_key(), ip_window, app.config.get(
                "AUTH_REGISTER_RATE_LIMIT_MAX_ATTEMPTS", 20))]
            if account_key:
                limits.append((account_key, account_window, app.config.get(
                    "AUTH_REGISTER_ACCOUNT_LOCKOUT_MAX_ATTEMPTS", 10)))
            # SQLite serializes these writes, so concurrent workers cannot all
            # pass a separate count/read check before recording their request.
            for key, window_size, maximum in limits:
                window = now - now % window_size
                statement = sqlite_insert(AuthQuota).values(key=key, window=window, count=1)
                statement = statement.on_conflict_do_update(
                    index_elements=["key", "window"], set_={"count": AuthQuota.count + 1},
                    where=AuthQuota.count < maximum)
                result = db.session.execute(statement)
                if maximum <= 0:
                    db.session.rollback()
                    return True
                if result.rowcount == 0:
                    # Stop before charging an unrelated account for a blocked
                    # IP, but retain the IP charge when the account is blocked.
                    db.session.commit()
                    return True
            AuthQuota.query.filter(AuthQuota.window < now - max(ip_window, account_window) * 2).delete(synchronize_session=False)
            db.session.commit()
            return False

        limits = [(auth_rate_limit_key(), ip_window, app.config.get("AUTH_RATE_LIMIT_MAX_ATTEMPTS", 5))]
        if account_key:
            limits.append((account_key, account_window, app.config.get("AUTH_ACCOUNT_LOCKOUT_MAX_ATTEMPTS", 5)))

        # The first DELETE takes SQLite's write lock. Reserve both slots before
        # releasing it so concurrent password checks count against the limits.
        prune_auth_attempts(window_seconds=max(ip_window, account_window))
        for key, window, maximum in limits:
            prune_auth_attempts(key, window)
            if AuthAttempt.query.filter_by(key=key).count() >= maximum:
                db.session.commit()
                return True
        now = time()
        attempts = [AuthAttempt(key=key, attempted_at=now) for key, _, _ in limits]
        db.session.add_all(attempts)
        db.session.flush()
        g.auth_reservation = (now, [attempt.id for attempt in attempts])
        db.session.commit()
        return False

    def record_auth_failure():
        # Failed checks retain their reservations until the window expires.
        log_security_event("login_failure" if request.endpoint == "login" else "authentication_failure")

    def clear_auth_failures(email=None):
        # A success must not reset shared IP protection for other accounts.
        now, ids = g.auth_reservation
        AuthAttempt.query.filter(
            AuthAttempt.id.in_(ids), AuthAttempt.attempted_at == now,
        ).delete(synchronize_session=False)
        if email:
            AuthAttempt.query.filter_by(key=auth_account_lockout_key(email)).delete(synchronize_session=False)

    def reset_auth_rate_limits():
        db.session.query(AuthAttempt).delete(synchronize_session=False)
        db.session.query(AuthQuota).delete(synchronize_session=False)
        db.session.commit()

    def validate_url_surface():
        if not is_safe_input(request.path, max_length=2048):
            log_security_event("invalid_path")
            abort(400)

        allowed_params = allowed_query_params_for_current_endpoint()

        for key, values in request.args.lists():
            if (
                key not in allowed_params
                or len(values) != 1
                or not is_safe_input(key, max_length=64, allow_path_separators=False)
            ):
                log_security_event("invalid_query_parameter")
                abort(400)

            value = values[0]
            if "<" in value or ">" in value or not query_param_is_safe(key, value):
                log_security_event("invalid_query_value", parameter=key)
                abort(400)

    @app.before_request
    def validate_url_and_query_parameters():
        validate_url_surface()
        recipe_id = (request.view_args or {}).get("recipe_id")
        if recipe_id is not None and not 1 <= recipe_id <= MAX_RECIPE_ID:
            abort(404)

    @app.before_request
    def protect_against_csrf():
        if request.method in SAFE_METHODS:
            return

        fetch_site = request.headers.get("Sec-Fetch-Site", "").lower()
        if fetch_site == "cross-site":
            log_security_event("cross_site_post_blocked")
            abort(403)

        sent_token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
        expected_token = session.get("_csrf_token")
        if (
            not isinstance(sent_token, str) or not isinstance(expected_token, str)
            or not sent_token.isascii() or not expected_token.isascii()
            or not secrets.compare_digest(sent_token, expected_token)
        ):
            log_security_event("csrf_validation_failed")
            abort(400)

    @app.after_request
    def set_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.endpoint == "static" and response.status_code in (200, 206, 304):
            version = request.args.get("v")
            if version and version == static_asset_version(request.view_args["filename"]):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                response.headers["Cache-Control"] = "public, no-cache"
            response.headers.pop("Pragma", None)
            response.headers.pop("Expires", None)
        else:
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["X-Permitted-Cross-Domain-Policies"] = "none"
        response.headers.pop("Server", None)
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if app.config.get("SECURITY_HSTS_ENABLED"):
            response.headers["Strict-Transport-Security"] = (
                f"max-age={app.config.get('SECURITY_HSTS_MAX_AGE', 31536000)}; includeSubDomains"
            )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "style-src 'self'; "
            "script-src 'self'; "
            "img-src 'self' data:; "
            "font-src 'self'; "
            "connect-src 'self'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "frame-ancestors 'none'; "
            "form-action 'self'"
        )
        if app.config.get("SESSION_COOKIE_SECURE"):
            response.headers["Content-Security-Policy"] += "; upgrade-insecure-requests"
        return response

    app.jinja_env.globals["csrf_token"] = generate_csrf_token
    app.jinja_env.globals["static_asset_url"] = static_asset_url
    app.jinja_env.globals["query_string"] = query_string
    app.jinja_env.globals["query_string_for"] = query_string_for
    app.extensions["security_tools"] = {
        "log_security_event": log_security_event,
        "rotate_csrf_token": rotate_csrf_token,
        "is_auth_rate_limited": is_auth_rate_limited,
        "record_auth_failure": record_auth_failure,
        "clear_auth_failures": clear_auth_failures,
        "auth_account_lockout_key": auth_account_lockout_key,
        "reset_auth_rate_limits": reset_auth_rate_limits,
    }

    with app.app_context():
        # Register the remaining models before creating tables.
        from models.favorite import Favorite
        from models.user import User

        db.create_all()
        # Retire account links left by older installations without changing their schema.
        if inspect(db.engine).has_table("account_token"):
            with db.engine.begin() as connection:
                connection.execute(text("DELETE FROM account_token WHERE purpose IN ('verify', 'reset')"))
        ensure_user_schema(app)
        ensure_user_email_schema(app)
        ensure_recipe_schema()
        ensure_operational_indexes()
        remove_retired_search_activity_schema()
        if app.config.get("AUTO_BOOTSTRAP_DATA", True):
            from services.data_loader import bootstrap_recipe_data

            bootstrap_recipe_data(app.config["DATASET_PATH"])

    @app.errorhandler(SecurityError)
    def security_error(error):
        return (
            "<!doctype html><title>Bad Request</title>"
            "<h1>Bad Request</h1>"
            "<p>The request could not be processed.</p>"
        ), 400

    @app.errorhandler(400)
    def bad_request(error):
        return render_template(
            "error_view.html",
            title="Bad Request",
            status_code=400,
            message="The request could not be processed. Please review your input and try again.",
        ), 400

    @app.errorhandler(403)
    def forbidden(error):
        return render_template(
            "error_view.html",
            title="Access Denied",
            status_code=403,
            message="You do not have permission to access this page.",
        ), 403

    @app.errorhandler(404)
    def page_not_found(error):
        return render_template(
            "error_view.html",
            title="Page Not Found",
            status_code=404,
            message="The page you requested is unavailable or may have moved.",
        ), 404

    @app.errorhandler(405)
    def method_not_allowed(error):
        return render_template(
            "error_view.html",
            title="Method Not Allowed",
            status_code=405,
            message="This action is not available for the requested method.",
        ), 405

    @app.errorhandler(413)
    def request_entity_too_large(error):
        return render_template(
            "error_view.html",
            title="Request Too Large",
            status_code=413,
            message="The submitted data is too large. Please shorten your input and try again.",
        ), 413

    @app.errorhandler(429)
    def too_many_requests(error):
        return render_template(
            "error_view.html",
            title="Too Many Requests",
            status_code=429,
            message=getattr(error, "description", None)
            or "Too many requests were submitted. Please wait a moment and try again.",
        ), 429

    @app.errorhandler(SQLAlchemyError)
    def database_error(error):
        db.session.rollback()
        app.logger.error(
            "database_error endpoint=%s method=%s error_type=%s",
            request.endpoint,
            request.method,
            type(error).__name__,
        )
        return render_template(
            "error_view.html",
            title="Service Unavailable",
            status_code=500,
            message="The recipe service is temporarily unavailable. Please try again in a moment.",
        ), 500

    @app.errorhandler(500)
    def server_error(error):
        exception = getattr(error, "original_exception", None) or error
        app.logger.error(
            "server_error endpoint=%s method=%s error_type=%s",
            request.endpoint,
            request.method,
            type(exception).__name__,
        )
        return render_template(
            "error_view.html",
            title="Server Error",
            status_code=500,
            message="Something unexpected happened. Please try again shortly.",
        ), 500

    from routes import register_routes

    register_routes(app)

    return app


app = None if os.environ.get("COGNICOOK_SKIP_APP_BOOTSTRAP") == "1" else create_app()

if __name__ == "__main__":
    if app is None:
        app = create_app()
    app.run()
