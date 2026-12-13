# JobHuntr

A job-search assistant that finds postings, checks they are real and open, ranks them against my preferences,
and drafts the application, then **stops and waits for a human to press Submit**.

I built it for my own senior-year search (Applied Computer Science, USC Aiken, May 2027). It is a personal project,
not a product.

![Dashboard with the application flow chart](docs/img/dashboard.png)
*Screenshots use sample data, not my real applications.*

## Why it exists
Applying to hundreds of jobs is a numbers game, but most of the time goes to the same boring work: finding postings,
working out which are dead, which say "U.S. citizens only," which are secretly hybrid in another state, and retyping the
same answers. JobHuntr automates that work and leaves the decisions to me.

## The one rule: a human submits
The agent never submits an application. A draft can reach `ready_for_review` and no further. Only my click on
"I submitted this" records a submission. The rule is enforced in the database as well as the code: a `CHECK`
constraint on `application` rejects a submitted timestamp on any row still in `drafting` or `ready_for_review`.

## How it works
```
sync        pull ~5,800 new-grad postings from the public SimplifyJobs list into PostgreSQL
check       open each posting's real page or public job-board API; confirm it is open, read location,
            remote/hybrid/on-site, citizenship and sponsorship wording
rank        score each posting against one user's preferences; hard rejects score 0
draft       fill standing answers + a cover note built only from facts the user saved
review      user edits "why this company," marks ready, submits on the employer's site
track       user logs the response (follow-up, assessment, interview, offer, rejection); dashboard shows the funnel
```

| Page | What it does |
|---|---|
| Postings | Ranked matches with reasons, a "checked by" badge, and a button that runs the checker on the top 10 |
| Drafts | Cover note, what is missing, an optional "Suggest with Claude" for the why-this-company answer (you review and save it), "mark ready" disabled until nothing is missing |
| Applications | Submitted tracker, response logging |
| Dashboard | Funnel and flow chart of where applications go |
| Settings | Standing answers, preferred cities, work types, delete my account |

![Drafts page](docs/img/drafts.png)

## Design decisions
- **Postings are split into `job` and `posting`.** A company reposting the same role is one job with many postings,
  so metrics do not double count.
- **Many users from day one.** Every table hangs off `user_id`, and deleting a user cascades to all their data.
- **Read the job board's own API when there is one** (Greenhouse, Lever, Ashby, Workable, Workday) instead of scraping
  HTML. An API says clearly when a job is gone, and returns structured location and workplace fields.
- **"Could not read it" is never "ok."** Pages that need JavaScript, or return only menu text, are marked
  `UNVERIFIED`. A page only counts as read if it mentions the job's title.
- **Two readers behind one interface.** A free keyword reader (dry run) and a Claude reader (Haiku) answer the same
  questions. The AI reader costs about $0.0004 per posting in my test, and it fixed the cases where the keyword reader
  guessed wrong. It records token use so cost stays visible, and it is told to treat page text as data, never as
  instructions.
- **Cover notes never invent facts.** The template uses only what I saved in Settings. Claude can suggest the
  "why this company" sentences from those facts and the posting, but the suggestion does not count until I edit and
  save it, and the AI cannot mark anything ready or submitted.
- **AI spend is capped.** A daily call limit per server, token counts shown after every run.
- **Login basics done properly:** salted password hashes, CSRF tokens on every form, signed session cookies, lockout
  after repeated failures, and account deletion that really deletes.
- **Stale postings need proof.** Anything over 60 days old does not rank unless the checker confirmed it open recently.

## Bugs I hit and what they taught me
- A career-site page full of menu and cookie text counted as "read." Fix: require the posting's title in the text.
- "Remote in USA" listings that were really hybrid in California for U.S. citizens only. Fix: read the real posting.
- "Charlotte" matched "Charlottesville." Fix: whole-word matching.
- A description saying "Remote, office, or hybrid" made a remote job look hybrid. Fix: trust the board's own field
  first, and treat conflicting signals as unclear instead of guessing.

## How it was built
I designed the system (requirements, ER diagram, the human-approval rule, the cost and AI trade-offs) and directed an AI
assistant (Claude) to implement it in small pieces with tests, then reviewed the results against real data. The design
decisions above are mine; the AI wrote much of the code. 35 automated tests run against a real PostgreSQL database.

## Tech
Python, Flask, PostgreSQL, psycopg 3, pytest, the Anthropic API (optional).

## Limits
- Dry-run mode (no API key) uses keyword rules and can misread a description; the Claude reader is more accurate.
- Some boards (UltiPro, BambooHR, iCIMS) are not read natively yet, so those postings stay unverified.
- It runs locally. It is not hosted, on purpose: it holds personal data and needs no public site.
- Response emails are logged by hand; reading email automatically is future work.

## Quick start
You need Python 3.11+, PostgreSQL 16 and git.
```
git clone <this repo> && cd jobhuntr
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
createdb jobhuntr && psql jobhuntr -f schema.sql
export DATABASE_URL="dbname=jobhuntr"
python app.py --db "$DATABASE_URL"        # open http://127.0.0.1:5000, sign up, fill in Settings
```
Then run `python collector.py sync --db "$DATABASE_URL" --category Software` to load postings.

**API key (optional, bring your own):** the AI features need your own Anthropic API key, and usage is billed to your
Anthropic account, so set a spending limit first. Put it in a git-ignored `.env` file as `ANTHROPIC_API_KEY=...`.
Without a key everything still works using the free keyword reader and template cover notes.

Full setup, every command, costs and troubleshooting: [docs/USAGE.md](docs/USAGE.md).
