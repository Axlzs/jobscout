# jobscout

Gathers job listings from several boards into one place, scores them against
your keywords, and shows only the relevant ones, and on repeat runs only the
ones you haven't seen yet.

```
pip install -r requirements.txt
cp .env.example .env           # then fill in DATABASE_URL
python run.py fetch           # scrape everything into the database (run this daily)
python run.py list            # relevant open jobs, read from the DB, no network
python run.py list --new 1    # ...only ones first seen in the last day
python run.py mark 42 applied --cv my_CV_Indra.tex
python run.py mark 17 hidden  # never show this one again
python run.py rescore         # after editing the filter in config.toml
```

cv.lv is scraped in full (every open listing, about 8 requests), and the filter
decides what is relevant. After a change that brings in many old listings at
once, such as a new board, use `python run.py fetch --no-notify` so Telegram
isn't flooded. On GitHub: Actions → Daily fetch → Run workflow, and untick
"Send Telegram messages".

Requires Python 3.11+ (uses the built-in `tomllib`).

## How it fits together

```
config.toml ──► sources/  (one class per board)  ──► Job objects
                 ├─ cvlv.py       JSON API, no HTML parsing
                 └─ html_board.py generic CSS-selector scraper
                                  │
                 filtering.py  ◄──┘  keyword score, title excludes
                 storage_pg.py      Postgres: dedupe, "is this new?", per-user data
                 run.py             CLI, prints table / writes CSV
                 app.py             web dashboard with Google login
```

## The database

Postgres 15 or newer (a free Supabase project works). The schema is in
`jobscout/schema_pg.sql`. Listings are shared; everything else belongs to a user.

| table / view          | per user? | what it holds |
|-----------------------|-----------|---------------|
| `jobs`                |     | every listing ever seen, relevant or not, plus the board's raw JSON (minus the description, which has its own column) |
| `scrape_runs`         |     | one row per source per fetch: counts, ok/failed, error text |
| `users`               |     | who uses this; user 1 is the owner |
| `preferences`         | yes | their filter and daily notification limit, from the Preferences tab; without a row, the owner uses `config.toml` |
| `job_scores`          | yes | the filter's verdict per job, tagged with a hash of the filter |
| `job_tracking`        | yes | their actions: saved / applied / interview / hidden, CV sent, notes |
| `notifications`       | yes | which jobs were sent to them on Telegram, so nothing is sent twice |
| `v_user_inbox`        | yes | relevant + still open + not handled, cross-board duplicates collapsed |
| `v_user_applications` | yes | what they've applied to and its status |

### Other users

Everyone has their own filter, inbox, statuses and notifications. Invite someone with
the address of their Google account; they log in to the dashboard and set up their own
filter on the Preferences tab:

```
python run.py user-add Anna --email anna@gmail.com
python run.py user-set 2 --off        # no more access or notifications (--on to undo)
python run.py users
```

For Telegram they have to press Start in the bot, and you add their chat id with
`user-set 2 --chat 12345`.

Your own filter is in `config.toml` until you press Save on the Preferences tab. From
then on the saved one is used, for you too.

A filter can also be loaded from a file:

```toml
# anna.toml - same settings as [filter] in config.toml
min_score = 4
exclude_in_title = ["vecākais"]
[terms]
accountant = 3
"grāmatvedis" = 3        # Latvian letters, spaces and symbols need quotes
```

```
python run.py user-set 2 --filter anna.toml --max-per-day 10
python run.py --user 2 list                                   # what they would see
```

### Notifications

After each fetch every active user is sent their new relevant jobs, best first, up
to `max_per_day` (yours is in `config.toml`); the rest follow the next day. What
fails to send is retried on the next runs, for 3 days. One user's problem doesn't
affect the others, and the run only counts as failed if nobody could be reached.

Everything is stored, not only the matches. When you change your keywords,
`rescore` re-judges the stored rows without scraping again, and a job you
filtered out last week can show up now.

Open it with any Postgres tool (`psql`, DBeaver, the Supabase SQL editor) for your
own queries. Always filter per-user tables and views by `user_id`:

```sql
-- which companies post relevant roles most often
SELECT company, count(*) FROM jobs j JOIN job_scores s ON s.job_id = j.id
WHERE s.user_id = 1 AND s.is_relevant GROUP BY company ORDER BY 2 DESC LIMIT 10;

-- search everything, ranked: DevOps roles that mention Terraform but not Azure
SELECT title, company, url FROM jobs
WHERE search @@ websearch_to_tsquery('simple', 'devops terraform -azure')
ORDER BY ts_rank(search, websearch_to_tsquery('simple', 'devops terraform -azure')) DESC;

-- pull a field the parser doesn't extract, straight from the raw record
SELECT title, raw->>'remoteWork' FROM jobs WHERE source = 'cv.lv';
```

### Setting it up, and upgrading

Tables are created on the first run against an empty database. An existing
database is never changed on its own: when the code needs a newer schema, every
command stops and tells you to run

```
pg_dump -Fc "$DATABASE_URL" -f db_backup/jobscout-$(date +%F).dump   # back up first
python run.py migrate
```

Deploy the new code right after migrating (merge to `main`, then `fly deploy`): the old
code refuses to start on an upgraded database.


## The dashboard

`app.py` starts the web app and passes on the login settings, `dashboard.py` is the page.
Google only confirms who someone is; whether they get in depends on the `users` table.

### Google login, once

1. In the [Google Cloud console](https://console.cloud.google.com/auth/overview), create a
   project and set up the consent screen: audience "External". The app only asks for name
   and email.
2. Under Clients, create an OAuth client of type "Web application" with these authorized
   redirect URIs (the second one once you know your Fly.io app name):
   - `http://localhost:8501/oauth2callback`
   - `https://<app>.fly.dev/oauth2callback`
3. Put the client id, the client secret and your own `COOKIE_SECRET` in `.env`, see
   `.env.example`.
4. Allow yourself in: `python run.py user-set 1 --email you@gmail.com`

Then `streamlit run app.py`.

### Fly.io, once

```
fly auth login
fly apps create <app>             # then put the same name in fly.toml
grep -E '^(DATABASE_URL|GOOGLE_CLIENT_ID|GOOGLE_CLIENT_SECRET|COOKIE_SECRET)=' .env | fly secrets import --stage
fly deploy --ha=false             # one machine is enough
```

After that, `fly deploy` publishes a new version. It sleeps when nobody uses it and wakes up
on the next visit; `min_machines_running` in `fly.toml` changes that. `fly logs` shows
what it is doing. The image only contains the files allowed in `.dockerignore`.

If `COOKIE_SECRET` leaks, replace it: whoever has it can log in as any user. Changing it
logs everyone out.

## Tests

```
pip install -r requirements-dev.txt
JOBSCOUT_TEST_DSN=postgresql://localhost/jobscout_test python -m pytest
```

Point it at a **throwaway** database: the tests drop all tables in it. Without
the variable, everything that needs a database is skipped. `./full_test.sh` does
it all in Docker.

The tests never touch cv.lv, Supabase or Telegram: `tests/conftest.py` blanks
`DATABASE_URL` and the bot token before `.env` is loaded, and fails any test that
tries to open an outside connection.

On GitHub, `.github/workflows/tests.yml` runs the whole suite, including
Postgres in a service container, on every pull request to `main`.

## Running it daily

Linux / macOS (`crontab -e`), every day at 08:15:

```
15 8 * * * cd /path/to/jobscout && /usr/bin/python3 run.py fetch >> fetch.log 2>&1
```

On Windows, use Task Scheduler with action `python run.py fetch` and
"Start in" set to the jobscout folder.

To check the scraping still works: `SELECT * FROM scrape_runs ORDER BY id DESC LIMIT 5;`.
A `failed` row, or `fetched = 0` several days in a row, means a site changed.

## Adding a board

1. **Look for a JSON API first.** Open the board's search page,
   DevTools → Network → Fetch/XHR, run a search, and see whether a request
   returns JSON. If yes, copy `sources/cvlv.py`, change the URL and field names,
   and register the class in `sources/__init__.py`. That's what cv.lv does,
   and it's much sturdier than HTML scraping.
2. **Otherwise use the HTML template.** Fill in the selectors in the
   `type = "html"` block in `config.toml` and set `enabled = true`.
   Run with `-v` to see each request and item count.

## Being a good citizen

- `net.py` waits `min_delay` seconds between hits to the same site, retries
  politely on 429/5xx, and checks `robots.txt`. Keep those on.
- Check each site's terms of use before adding it. LinkedIn in particular
  forbids scraping and actively blocks it, so leave it out.
- Running once or twice a day is plenty; listings don't change faster than that.

## Tuning the filter

After a run, look at what got through and what didn't:
- An irrelevant job got in → add a word from its title to `exclude_in_title`.
- Jobs pay too little → set `min_salary` (EUR per month before tax). It is compared with
  the most a job offers, and jobs that don't say what they pay are kept.
- A good job was missed → lower `min_score` or add a term it uses.
- Matched terms are printed under each result, so you can see *why* it scored.
