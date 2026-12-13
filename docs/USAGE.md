# JobHuntr: setup and usage

JobHuntr never submits an application. It prepares drafts; you submit on the employer's site and then record it.

## What you need
- Python 3.11 or newer, PostgreSQL 16, git
- **Optional: your own Anthropic API key.** See [API key](#api-key-optional-bring-your-own). Everything works without one,
  just less accurately.

## Setup (Mac)
```
brew install postgresql@16 && brew services start postgresql@16
git clone <this repo> && cd jobhuntr
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
createdb jobhuntr
psql jobhuntr -f schema.sql
export DATABASE_URL="dbname=jobhuntr"
```
Re-run the `source` and `export` lines in every new terminal window.

## First run
1. **Start the page:** `python app.py --db "$DATABASE_URL"`, then open http://127.0.0.1:5000 and **Sign up**.
2. **Settings:** fill in your standing answers (name, email, phone, address, LinkedIn, school, degree, graduation, and a
   line or two about what you have built), your preferred cities, the work types you accept, and whether you need sponsorship.
   Nothing is invented: cover notes use only what you type here.
3. **Get postings** (in a second terminal, venv active): `python collector.py sync --db "$DATABASE_URL" --category Software`
   This downloads the public SimplifyJobs new-grad list (about 5,800 postings) into your database.
4. **Check them:** on the **Postings** page press **Check the top 10 now**, or from the terminal:
   `python checker.py --db "$DATABASE_URL" --user-id 1 --limit 10`
   (find your id with `psql jobhuntr -c "SELECT user_id, email FROM app_user"`).
5. **Draft:** on Postings press **Draft this**, then open **Drafts**. Write the "why this company" answer (or press
   **Suggest with Claude** if you have a key), edit, **Save**, then **Mark ready for review**.
6. **Apply on the employer's site yourself**, then press **I submitted this** on the **Applications** page.
7. **Track responses** on the Applications page (follow-up, assessment, interview, offer, rejection). The Dashboard shows the flow.

## API key (optional, bring your own)
Without a key, JobHuntr uses a free keyword reader to check postings and a template for cover notes. With a key it can:
- read postings with Claude Haiku (more accurate: it understands sentences, not just keywords), and
- suggest the "why this company" sentences with Claude Sonnet, from your saved facts and the posting only.

**Each person needs their own key, and usage is billed to that person's Anthropic account.**
1. Create an account and key at https://console.anthropic.com, and **set a monthly spending limit** first.
2. Save the key in a file named `.env` in the project folder (git ignores it):
   ```
   read -s K; printf 'ANTHROPIC_API_KEY=%s\n' "$K" > .env; chmod 600 .env; unset K
   ```
3. Restart the page. In the terminal, add `--reader claude` to `checker.py` (add `--upgrade` to also re-read postings the
   keyword reader already checked).

Notes
- Never paste the key in chat or commit it. If it leaks, delete it in the Console and make a new one.
- A real environment variable beats `.env`. If you get `401 invalid x-api-key`, run `unset ANTHROPIC_API_KEY` and retry.
- Rough cost from testing: about $0.0004 per posting checked, and about a cent per suggestion (an estimate; check the
  Anthropic pricing page). Token counts print after every run. The web page caps AI calls at 100 a day per server.

## Commands
| Command | What it does |
|---|---|
| `python collector.py sync --db "$DATABASE_URL" --category Software` | Download postings |
| `python collector.py rank --db "$DATABASE_URL" --user-id 1 --limit 20` | Show best matches (`--save` also creates drafts) |
| `python collector.py mark-applied --db "$DATABASE_URL" --user-id 1 URL...` | Record applications you already sent |
| `python checker.py --db "$DATABASE_URL" --user-id 1 --limit 10 [--reader claude] [--upgrade]` | Verify postings |
| `python drafter.py set-answer --db "$DATABASE_URL" --user-id 1 KEY "value"` | Save a standing answer without the web page |
| `python app.py set-password --user-id 1 --email you@example.com` | Set a password for a user created in SQL |

Postings on Greenhouse, Lever, Ashby, Workable and Workday are read through each system's public job API, where a missing
job means it was taken down. Other pages are read as plain text. A page that cannot be read, or never mentions the job's
title, is marked UNVERIFIED, never "ok." Postings older than 60 days do not rank unless they were checked open recently.

## Upgrading an older database
Run any migrations newer than your version, in order: `psql jobhuntr -f migrations/002_verified.sql`, `003_...`, `004_draft.sql`.

## Tests
```
createdb jobhuntr_test
TEST_DATABASE_URL="dbname=jobhuntr_test" pytest -q    # the tests wipe that database, so never point it at real data
```
No API key or internet is needed: the AI is replaced with a fake in tests.

## Security notes
Passwords are salted hashes; forms carry CSRF tokens; sessions are signed cookies (key in `.secret_key`, git-ignored);
five wrong passwords lock that email for a minute; "Delete my account" in Settings removes the user and all their data.
The built-in Flask server is for local use. It is not set up to be put on the internet as-is.

## Limits
- Without a key the keyword reader can misread a description that lists several work options.
- UltiPro, BambooHR and iCIMS pages are not read through an API yet.
- Response emails are logged by hand.
