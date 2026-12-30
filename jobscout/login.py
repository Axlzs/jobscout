"""Who is looking at the dashboard. Google confirms the email address; the users
table decides whether that address may come in."""
import os

import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

GOOGLE = "https://accounts.google.com/.well-known/openid-configuration"


def app_url() -> str:
    """Where the app is reachable; Google sends people back to this address."""
    if os.environ.get("APP_URL"):
        return os.environ["APP_URL"].rstrip("/")
    if os.environ.get("FLY_APP_NAME"):               # set by Fly.io
        return f"https://{os.environ['FLY_APP_NAME']}.fly.dev"
    return "http://localhost:8501"


def auth_secrets() -> dict:
    """Streamlit's [auth] settings, or {} when login isn't set up."""
    names = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "COOKIE_SECRET")
    client_id, client_secret, cookie_secret = (os.environ.get(n, "").strip() for n in names)
    if not (client_id and client_secret and cookie_secret):
        return {}
    # Anyone who guesses it can sign their own login cookie and be any user
    if len(cookie_secret) < 32:
        raise SystemExit("COOKIE_SECRET must be at least 32 random characters, see .env.example")
    return {"auth": {
        "redirect_uri": f"{app_url()}/oauth2callback",
        "cookie_secret": cookie_secret,
        "client_id": client_id,
        "client_secret": client_secret,
        "server_metadata_url": os.environ.get("OIDC_METADATA_URL") or GOOGLE,
    }}


def is_set_up() -> bool:
    try:
        return "auth" in st.secrets
    except StreamlitSecretNotFoundError:       # no settings at all
        return False


def signed_in() -> dict | None:
    """What Google says about the visitor, or None if they aren't signed in."""
    return st.user.to_dict() if st.user.is_logged_in else None


def find_user(store, profile: dict) -> dict | None:
    """The invited, active user behind a Google profile."""
    # an unverified address could be somebody else's
    if profile.get("email_verified") is not True or not profile.get("email"):
        return None
    return store.user_by_email(profile["email"])


def require_user(store) -> dict:
    """The current user. Anyone else gets a login page and the script ends here."""
    if not is_set_up():
        st.error("Login isn't set up. Set GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and "
                 "COOKIE_SECRET (see the README), and start the app with "
                 "`streamlit run app.py`.")
        st.stop()
    profile = signed_in()
    if profile is None:
        st.title("JobScout")
        st.write("New job listings that match what you're looking for.")
        st.button("Log in with Google", type="primary", on_click=st.login)
        st.caption("[Privacy policy](/privacy)")
        st.stop()
    user = find_user(store, profile)
    if user is None:
        st.title("JobScout")
        st.warning(f"{profile.get('email', 'This account')} isn't invited. Ask the person who "
                   "sent you here to add this address, or use another account.")
        st.button("Log out", on_click=st.logout)
        st.stop()
    return user
