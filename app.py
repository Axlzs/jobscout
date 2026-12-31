"""The web app: `streamlit run app.py`. The page itself is dashboard.py.

It is started through this file so that the login settings can come from
environment variables (or .env) like everything else, instead of a separate
secrets.toml.
"""
from pathlib import Path

from dotenv import load_dotenv
from streamlit.starlette import App

from jobscout.login import auth_secrets
from jobscout.privacy import ROUTES

load_dotenv()
app = App(Path(__file__).with_name("dashboard.py"), secrets=auth_secrets(),
          routes=ROUTES)
