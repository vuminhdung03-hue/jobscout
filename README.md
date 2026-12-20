# jobscout

Finds **live, newly posted jobs** straight from company hiring systems (Greenhouse, Lever, Ashby,
Workday, SmartRecruiters, Workable, Recruitee),
then filters out **scams**, **stale/closed postings**, **roles that require U.S. citizenship or clearance**,
and anything outside your target roles and locations.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env
jobscout check          # validate config
jobscout run            # crawl and print NEW matching jobs
jobscout list           # accepted jobs from the last 7 days
jobscout list --status review     # unclear ones (e.g. "able to obtain clearance")
jobscout list --status rejected   # see why things were filtered (tune your rules here)
jobscout export         # write the website to site/ (open site/index.html)
pytest                  # 125 tests, no network needed
```

Add companies in `config/companies.yaml`, and set your roles and locations in `config/profile.yaml`.
Each board on the same ATS needs a distinct `name` (e.g. `Stripe` and `Stripe (Intl)`); `jobscout check` reports clashes.
To find a company's board, open their careers page and look where the job links go:

| Links go to | Config entry |
|---|---|
| `boards.greenhouse.io/<slug>` | `{ name: X, ats: greenhouse, slug: <slug> }` |
| `jobs.lever.co/<slug>` | `{ name: X, ats: lever, slug: <slug> }` |
| `jobs.ashbyhq.com/<slug>` | `{ name: X, ats: ashby, slug: <slug> }` |
| `jobs.smartrecruiters.com/<slug>` | `{ name: X, ats: smartrecruiters, slug: <slug> }` (case-sensitive) |
| `apply.workable.com/<slug>` | `{ name: X, ats: workable, slug: <slug> }` |
| `<slug>.recruitee.com` | `{ name: X, ats: recruitee, slug: <slug> }` |
| `<company>.wd5.myworkdayjobs.com/<Site>` | `{ name: X, ats: workday, url: "https://<company>.wd5.myworkdayjobs.com/<Site>" }` |

## Running it every 10 minutes (GitHub Actions + website)

`.github/workflows/jobscout.yml` checks every board about every 10 minutes and publishes
the results as a web page on GitHub Pages: **Matches**, **Needs a look**, and
**Filtered out** (with the reason), with a NEW badge on jobs found in the last 24 hours.

1. Push this project to a GitHub repository.
2. Settings → Pages → Source: **GitHub Actions**.
3. Actions → **jobscout** → **Run workflow** once. After that it runs on its own.
   The page is at `https://<you>.github.io/<repo>/`.

How it works: each run restores the database from the `jobscout-data` branch (one
gzipped file, force-pushed, so history doesn't grow), checks all boards, saves the
database back, and deploys the page. The first run sees every job for the first
time, so NEW badges only start from the second run.

Things to know:
- **Cost.** Every 10 minutes is about 4,300 runs a month. That's free in a *public*
  repository. A private repository's free plan includes 2,000 minutes a month and
  needs a paid plan for Pages, so for a private repo change the cron to
  `"*/30 * * * *"` and expect to pay for Pages, or keep it public.
- **Public means public.** With a public repo, anyone can see your config, your
  profile and the job page. It holds no secrets, but it does show what you're looking for.
- **Timing.** GitHub starts scheduled runs late when it's busy (often 5–15 minutes,
  sometimes more), so "every 10 minutes" is approximate.
- **Pausing.** GitHub disables scheduled workflows in a public repo after 60 days
  without activity and emails you first; re-enable it from the Actions tab.

## Architecture

```
config/*.yaml ──► settings.py (validated)
                     │
sources/ (Greenhouse, Lever, Ashby) ──uses──► http.py (SafeHTTP)
   │  each returns list[Job]   (models.py: one normalized schema)
   ▼
pipeline.py:  fetch (concurrent) → details for new jobs → per board: filters chain → storage → close missing (one transaction) → RunReport
export.py:    database → site/index.html (static, self-contained) + jobs.json
                                            │
          filters/: title → location → freshness → citizenship → scam
                                            │
                    storage/: SQLAlchemy (SQLite now, Postgres via DATABASE_URL)
```

Each layer has a single job and talks to the others through `Job`, `FilterResult` and `Evaluation`:

| To add…                        | Do this |
|--------------------------------|---------|
| A new ATS (Workable, etc.)     | Subclass `Source` in `sources/`, add it to `REGISTRY`, add the host to `ALLOWED_HOSTS` |
| A new rule (salary, visa, …)   | Subclass `Filter` in `filters/`, add to `default_chain()` |
| LLM scoring (Gemini)           | A `Filter` that runs only on `REVIEW` jobs, using `settings.gemini_api_key` |
| Alerts (email/Discord)         | Consume `RunReport.new_accepted` after `pipeline.run()` |
| Web dashboard (JobAI / Next.js)| Read the `jobs` table directly, or add a small API |

## How "new" and "outdated" work

- **New** means the posting's id has never been seen. Openings that share a title and location are separate
  postings and are each reported.
- **Repost:** a new id whose company + title + location (fingerprint) matches an earlier posting is stored with
  `is_repost = true`, a ghost-job signal. It is *not* alerted if that earlier posting was already shown to you
  (accepted or review) and is still open or closed within the last 30 days. It *is* alerted if the earlier one was
  rejected (e.g. it was stale) or closed longer ago.
- **Closed** means a job was on the board last run and isn't now, so `closed_at` is set. Boards that *failed* to
  fetch, or returned an unexpected response (e.g. an error object instead of a job list), are skipped, so an
  outage never closes real jobs.
- **Big boards are read in part.** Workday and SmartRecruiters list newest first, so jobscout reads pages
  until postings are older than `JOBSCOUT_MAX_JOB_AGE_DAYS` (at most `JOBSCOUT_MAX_LISTING_PAGES`, default 25).
  Their listings have no descriptions, so new jobs whose title passes get one detail request each
  (at most `JOBSCOUT_MAX_DETAILS_PER_BOARD`, default 30, per run; the rest wait for the next run).
  On a board read in part, a stored job missing from the listing is closed only after its own page
  confirms it's gone, because the board might not really be sorted.
- **Each board is saved in its own transaction.** A database error on one board is reported and leaves the others
  saved, and the run is always recorded as finished. On SQLite an overlapping run waits up to 30 s for the lock.
- **Stale** means the posted date is older than `JOBSCOUT_MAX_JOB_AGE_DAYS` (default 30).

## Citizenship rule

Rejected when the posting says U.S. citizenship is required, U.S. citizens only, U.S. person, ITAR,
or requires an active/required clearance (Secret, TS/SCI, public trust).
Sent to **review** for "able to obtain clearance" or "export control".
**Not mentioned counts as eligible.** "Authorized to work in the US" and "no sponsorship" do *not* reject.
Every rejection stores the matching sentence, so you can spot false positives.

## Security

- **SSRF-safe HTTP:** https only, host allowlist (subdomains only for Workday and Recruitee, whose company
  names become hostnames and are validated), no redirects, timeouts, response-size cap, bounded concurrency.
- **Website:** job data is untrusted. It's embedded as escaped JSON, inserted only as text, only `http(s)`
  links are made, and a Content-Security-Policy allows no script but the page's own.
- **Config validation:** slugs restricted to `[A-Za-z0-9_.-]`; YAML loaded with `safe_load`.
- **Untrusted HTML:** descriptions converted to plain text (scripts and styles dropped) and length-capped. Never render them as raw HTML.
- **Secrets:** come from env or `.env` only (gitignored), held as `SecretStr` so they never print in logs.
- **SQL:** all access goes through the SQLAlchemy ORM, so it's parameterized.
- **Polite crawling:** backoff on 429/5xx, honors `Retry-After`, identifies itself with a User-Agent.

## Scheduling elsewhere

Without GitHub Actions, run `jobscout run && jobscout export` from cron or Windows Task Scheduler,
and open `site/index.html`.
