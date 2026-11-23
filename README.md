# Cogni Cook

Cogni Cook is a Flask web app that recommends recipes from ingredients you have on hand. Find recipes you can cook now and similar dishes that need a few extra ingredients.

[Try the online demo](https://cogni-cook.onrender.com)

## How to use it

1. Enter at least three ingredients, excluding pantry staples like salt, sugar, and water.
2. Browse exact and similar matches. Use the diet and difficulty filters to narrow the results.
3. Open a recipe for measurements and step-by-step instructions. Create an account to save favorites.

## Run locally

Install Python 3.13. Clone or download this repository, then open a terminal in its folder.

Create and activate a virtual environment.

**Windows (PowerShell)**

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

**Linux**

```bash
python3 -m venv venv
source venv/bin/activate
```

Install the dependencies and start the app.

```bash
python -m pip install -r requirements.txt
python app.py
```

Open [Cogni Cook locally](http://127.0.0.1:5000). The app loads the included recipe dataset on first startup.

## Built with

Python, Flask, SQLite, SQLAlchemy, and scikit-learn.

Run the tests with `python -m unittest discover -s tests`.
