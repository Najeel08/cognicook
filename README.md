# Cogni Cook: Intelligent Recipe Recommendation System

Cogni Cook is a Flask-based web application that recommends recipes based on ingredients you already have. It provides exact ingredient matching, similarity-based recipe discovery, dietary and difficulty filters, user authentication, and saved favorites.

- **Live Demo:** [https://cogni-cook.onrender.com](https://cogni-cook.onrender.com)

## Features

- **Ingredient-Based Search:** Find dishes you can prepare using available ingredients.
- **Exact & Similar Matches:** Surfaces recipes you can make immediately, along with close matches requiring only a few extra items.
- **Dietary & Difficulty Filters:** Filter recommendations by diet type (vegetarian / non-vegetarian) and cooking difficulty (easy, medium, hard).
- **User Accounts & Favorites:** Verify your email, log in, recover or change your password, and bookmark recipes.
- **Detailed Recipe View:** Step-by-step cooking instructions, ingredient lists, and measurements.

## Tech Stack

- **Backend:** Python, Flask, Flask-Login
- **Database & ORM:** SQLite, SQLAlchemy
- **Machine Learning & Data:** scikit-learn (TF-IDF Vectorization, Cosine Similarity), pandas
- **Frontend:** HTML5, CSS3, JavaScript
- **Testing:** Python `unittest`

## Project Structure

- `app.py` - Application entry point, configuration, middleware, and error handlers.
- `routes.py` - Web endpoints, authentication flows, and view logic.
- `config.py` - Application and security settings.
- `models/` - SQLAlchemy database models (`User`, `Recipe`, `Favorite`, `AuthAttempt`).
- `services/` - Recommendation engine and dataset loader.
- `utils/` - Input validation, ingredient normalization, and pagination utilities.
- `templates/` & `static/` - Jinja2 HTML templates, styling, and client-side scripts.
- `dataset/` - Raw and canonical recipe datasets (`recipes.csv`).
- `scripts/` - Dataset cleaning and database import utilities.
- `tests/` - Automated test suite covering security, authentication, and recommendations.

## Local Setup

### 1. Create and activate a virtual environment

- **Windows (PowerShell):**
  ```powershell
  python -m venv venv
  .\venv\Scripts\Activate.ps1
  ```
- **macOS / Linux:**
  ```bash
  python3 -m venv venv
  source venv/bin/activate
  ```

### 2. Install dependencies

```bash
python -m pip install --require-hashes -r requirements.lock
```

### 3. Run the application

```bash
python app.py
```

Open `http://127.0.0.1:5000` in your web browser.

> Set the variables in `.env.example` in your shell or hosting configuration; this app does not automatically load `.env` files. Configure SMTP before using registration or password recovery. Recipe discovery remains public.

### Account email and production configuration

Set `PUBLIC_BASE_URL` to the public HTTPS origin (for example `https://cognicook.example`), plus `SMTP_HOST`, `SMTP_FROM`, `SMTP_PORT`, and, if required, `SMTP_USERNAME` and `SMTP_PASSWORD`. Port 587 uses STARTTLS; for port 465 set `SMTP_USE_SSL=1`. Both modes verify server certificates and use a 10-second socket timeout. Keep credentials in environment variables, never source control.

Registration sends a verification link. The link expires after 30 minutes, and its confirmation form must be submitted before an account is created. Registration and recovery return the same public message for existing and unknown email addresses. Recovery sends a generic message to each valid requested address to avoid a mail-delivery timing distinction; a link for an unknown account cannot create or authenticate a user. Requests are limited by IP and account in shared SQLite fixed windows. Delivery failures emit a redacted event; monitor `account_email_delivery_failed`.

Passwords require 15?256 characters, with spaces and Unicode allowed and a local common-password blocklist. Password changes and recovery revoke all sessions. Logout revokes its session immediately. Legacy cookies without a server session record are rejected.

For production set `COGNICOOK_ENV=production`, a newly generated `SECRET_KEY` of at least 32 characters, explicit `COGNICOOK_TRUSTED_HOSTS`, secure cookies, HTTPS `PUBLIC_BASE_URL`, and SMTP settings. Startup rejects session keys previously exposed in this repository. Use a production WSGI server behind HTTPS; for Linux, for example `gunicorn --bind 127.0.0.1:8000 app:app`. Configure the proxy to redact `/account/verify/*` and `/account/reset/*` from access logs; these paths contain short-lived bearer tokens. Application logs omit credentials, raw email addresses, token paths, and SQL parameters. Set log access controls and retention in your hosting platform.

Runtime dependencies are locked for CPython 3.13 on Windows and Linux in `requirements.lock`; `requirements.txt` lists direct dependencies. The lock uses official PyPI artifact SHA-256 hashes. Re-resolve and test dependency updates before replacing the lock; audit it with `python -m pip_audit -r requirements.lock` in an isolated maintenance environment. A clean advisory result is not proof that a dependency has no vulnerabilities.

## Running Tests

Execute the automated test suite using `pytest` or `unittest`:

```bash
pytest
```

or:

```bash
python -m unittest discover -s tests -p "test_*.py"
```

## Dataset Maintenance

- **Clean and preprocess raw dataset:**
  ```bash
  python scripts/clean_dataset.py
  ```

- **Import recipes into the local database:**
  ```bash
  python scripts/import_dataset.py
  ```


## Database migration and recovery

Back up SQLite with its backup API before deploying an update. Stop application workers during schema upgrades and dataset imports. Startup adds missing schema fields and initializes the durable recipe ID high-water mark; it never switches a corrupt database to an empty replacement. If the integrity check fails, restore a verified backup to the configured path before restarting. Do not copy just the main `.db` file while WAL writers are active.

CSV `source_id` values identify recipes across edits and reordering. Preserve each existing ID when changing a title or ingredients; assign a new unique ID to a genuinely new recipe. Imports update matched rows transactionally, retaining their URLs and favorites. Removed recipes lose their favorites and their numeric IDs are never reassigned. Legacy rows are adopted by unambiguous title/content matches; ambiguous matches stop the import. Do not use `--no-preserve-favorites` unless intentionally discarding favorites. Automatic imports occur at startup by default; use `AUTO_BOOTSTRAP_DATA=0` for deployments that run the import script explicitly.

## Password blocklist provenance

`utils/common_passwords.txt` is the public SecLists `Passwords/Common-Credentials/10k-most-common.txt` corpus, retrieved from https://github.com/danielmiessler/SecLists on 2026-11-21. Its SHA-256 is `68782d6a4a19a4768d5f15dd66bd534e7a33055cc755411e33f16d18c50fdcce`. The upstream MIT license is retained in `utils/common_passwords.LICENSE`. Entries are public examples, not application credentials. A few application-specific/common additions are also blocked.

## Historical exposure

Earlier Git commits contained session keys and account database snapshots. Runtime key rejection and session revocation mitigate cookie forgery; they cannot retract already copied account data. Rotate production session keys and any reused credentials, assess affected accounts, and remove the sensitive paths from all repository refs and hosting caches. Repository-history cleanup and production secret changes are separate operational steps; do not treat the code update as proof that old copies were erased.
