"""The privacy policy at /privacy, which Google's consent screen links to.
Keep it true: update it when the app starts storing or sharing something else."""
from starlette.responses import HTMLResponse
from starlette.routing import Route

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>JobScout privacy policy</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 1rem/1.6 system-ui, sans-serif; max-width: 42rem; margin: 0 auto; padding: 2rem 1rem; }
</style>
</head>
<body>
<h1>JobScout privacy policy</h1>
<p>Last updated: 1 January 2027</p>
<p>JobScout is a small, invite-only app, run by one person as a hobby. It collects public job
listings and shows each user the ones that match what they are looking for.</p>

<h2>What it gets from Google</h2>
<p>When you log in, Google tells JobScout your email address, name and profile picture. The email
address is used to check that you were invited and to find your account. The name and picture are
not used or saved in the database. JobScout can't see your password, emails, contacts or anything
else in your Google account.</p>

<h2>What it stores</h2>
<ul>
  <li>your email address, and a name for you entered by the person who invited you</li>
  <li>your preferences: words to look for and avoid, lowest pay, and notification
      settings</li>
  <li>how well job listings match your preferences, and what you did with them, such as saved or
      applied, with any notes</li>
  <li>if you use Telegram notifications: your Telegram chat id and which jobs were sent to you</li>
</ul>
<p>A login cookie in your browser holds what Google shared, so that you stay logged in for up to
30 days. Logging out removes it. There are no advertising or tracking cookies.</p>

<h2>Who can see it</h2>
<p>Other users can't see your data. The person who runs JobScout can, because they manage the
database. Your data is not sold or used for advertising. These services process it to make
the app work: Google (login), Fly.io (hosting), Supabase (database), GitHub (daily updates) and
Telegram (notifications, if you use them).</p>

<h2>Deleting it</h2>
<p>Your data is kept while you have an account. To see it, correct it or have it deleted, ask the
person who invited you or write to the contact address shown on Google's login screen. You can
also remove JobScout's access in your
<a href="https://myaccount.google.com/connections">Google account</a>.</p>

<p><a href="/">Back to JobScout</a></p>
</body>
</html>
"""


async def privacy(request):
    return HTMLResponse(PAGE)


ROUTES = [Route("/privacy", privacy)]
