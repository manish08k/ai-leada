# Multi-Agent Automation Suite

Agents: `browser_agent.py` (Selenium), `crm_agent.py` (HubSpot/Pipedrive/Zoho/Salesforce),
`email_agent.py` (IMAP/SMTP), `calendar_agent.py` (Google Calendar).
`orchestrator.py` wires them together. `features/` holds Cucumber-style (Behave) BDD scenarios.

## Setup
```bash
pip install -r requirements.txt
cp .env.example .env   # fill in credentials
```

Google Calendar needs a `credentials.json` (OAuth client) from Google Cloud Console.

## Run orchestrator directly
```bash
python orchestrator.py
```

## Run BDD (Cucumber/Behave) scenarios
```bash
behave features/
```

## Selectors
CSS selectors in `orchestrator.py` / feature steps target Indeed as an example —
swap them for your actual target site's DOM before running against a real page.

---

## Freelance client-acquisition pipeline (`freelance_pipeline.py`)

Finds project leads on freelance platforms, tracks them in a local
SQLite lead store (`leads.db`, created automatically — no CRM needed),
drafts a personalized outreach message for each new one, and only sends
after **you** approve it.

**Why no scraper for Freelancer.com/Upwork/Fiverr:** all three ban
scraping/bots in their ToS and will suspend accounts caught doing it, and
their anti-bot systems break Selenium scrapers anyway. So this pipeline
uses each platform's **official API** with your own token instead:

| Platform    | How leads come in                                              | What you need |
|-------------|------------------------------------------------------------------|---------------|
| Guru.com    | Real HTML scraper — genuine freelance marketplace, public listings with budget/description visible, no login | Nothing. No key, no login. |
| freelancermap.com | Real HTML scraper — genuine freelance IT-project marketplace, public listings, no login wall | Nothing. No key, no login. |
| RemoteOK    | Real scraper — hits RemoteOK's own free public JSON feed (`remoteok.com/api`) | Nothing. No key, no login. |
| We Work Remotely | Real scraper — parses WWR's own free public RSS feeds        | Nothing. No key, no login. |
| Working Nomads | Real scraper — hits Working Nomads' own free public JSON feed | Nothing. No key, no login. |
| Freelancer.com | Official REST API (`/api/projects/0.1/projects`)              | `FREELANCER_OAUTH_TOKEN` — generate at freelancer.com/developer, free |
| Upwork      | Official API only — Upwork killed its public RSS feed in Aug 2024, no scraping alternative exists anymore | `UPWORK_ACCESS_TOKEN` — requires an approved partner app |
| Fiverr      | No public leads API — CSV import fallback                       | Paste buyer-request details you're interested in into `fiverr_leads.csv` (columns: `title,snippet,source_url,contact_email`) |
| General web | Google Programmable Search API (official, not scraping results pages) | `GOOGLE_SEARCH_API_KEY` + `GOOGLE_SEARCH_CX` |

Six of these work out of the box with zero setup:
`python freelance_pipeline.py discover "python developer" --platforms remoteok weworkremotely workingnomads freelancermap guru`

## Automation & scheduling

`run-once` does a full cycle: discover → auto-approve (if configured) → check-replies →
follow-up → optional digest email. This is the single command to schedule.

```bash
python freelance_pipeline.py run-once "python developer" --auto-approve-score 5 --digest-to you@example.com
```

**Real unattended scheduling — cron (Mac/Linux):**
```bash
crontab -e
# every day at 9am:
0 9 * * * cd /path/to/build && /usr/bin/python3 freelance_pipeline.py run-once "python developer" --digest-to you@example.com >> pipeline.log 2>&1
```

**Windows Task Scheduler:** create a task that runs
`python freelance_pipeline.py run-once "python developer" --digest-to you@example.com`
with "Start in" set to this folder, trigger daily.

**`daemon`** runs the same cycle in a loop without needing cron — useful for quick testing,
less robust than OS-level scheduling for real unattended use since it dies if the process
does:
```bash
python freelance_pipeline.py daemon "python developer" --interval-hours 24 --digest-to you@example.com
```

**`--auto-approve-score N`** on `discover`/`run-once`/`daemon` sends outreach immediately
for leads scoring at/above N, no manual review. Leave unset (default) to keep every lead
in `review` until you approve it — auto-approve is opt-in, not the default.

Every step (source fetch, CRM sync, draft, send, inbox check, follow-up) is individually
wrapped so a single failure — a source's site being down, an SMTP hiccup, a network
blip — is logged and skipped rather than crashing the run or corrupting lead state.
Failed sends are left as `approved` (not silently marked `sent`) so `approve <id>` retries
cleanly next time.

## Contact enrichment

`--enrich-contacts` on `discover`/`run-once`/`daemon`: for a lead with a company name but
no captured email, `agents/enrichment.py` tries a best-effort public lookup before the
lead is scored — the same thing you'd do by hand before writing to someone.

Two strategies, tried in order: (1) Google Programmable Search for "`<company>` contact
email" then scans the top result for a real address, if `GOOGLE_SEARCH_API_KEY`/`CX` are
set; (2) a domain-guess fallback with no key needed — slugifies the company name into a
likely domain and checks the homepage/`/contact` page. Both filter out generic addresses
(`privacy@`, `noreply@`, etc.) and image-filename false positives.

This is genuinely best-effort: guessed domains are often wrong, and a miss is normal, not
an error — every network call has a short timeout and is wrapped so a bad company name or
dead domain never stops the pipeline. It's opt-in and off by default since it adds real
network time per lead; turn it on when contact coverage matters more than speed.

## Multi-query profiles

Run several saved searches — different skills, rates, platform sets — in one call instead
of one query at a time. Create a JSON file (see `profiles.example.json`):
```json
[
  {"name": "python_automation", "query": "python automation", "platforms": ["remoteok", "weworkremotely"],
   "min_score": 2, "auto_approve_score": 6, "enrich_contacts": true},
  {"name": "react_frontend", "query": "react frontend", "platforms": ["remoteok", "guru"], "min_score": 1}
]
```
Only `query` is required per profile; everything else falls back to sane defaults. A
malformed file fails fast at load time with a clear error rather than partway through a
run.
```bash
python freelance_pipeline.py run-once --profiles-file profiles.example.json --digest-to you@example.com
python freelance_pipeline.py daemon --profiles-file profiles.example.json --interval-hours 24
```
`check-replies` and `follow-up` run once per cycle regardless of profile count (inbox
state is global), and you get a single combined digest instead of one email per profile.
One bad profile (bad query, misconfigured platform) is isolated and logged, same as a
failing source — the rest of the profiles still run.

## Dashboard

```bash
python dashboard.py
```
Opens on http://127.0.0.1:5000. Overview page (funnel counts, top leads by score,
breakdown by source), full lead list with status filter, lead detail with the full draft
text, and one-click Approve+Send / Mark Won / Mark Lost — all calling the same pipeline
functions the CLI uses, so state stays consistent either way. Local only, no auth — don't
expose it outside your own machine.

## Why no Selenium/browser automation

`agents/browser_agent.py` (Selenium) is still in this repo and available if a future
target genuinely needs JS rendering. It isn't used by any source above because none
of them need it — RemoteOK, Working Nomads, and freelancermap all return plain,
server-rendered HTML/JSON to a simple `requests.get()`, no browser required. I also
checked PeoplePerHour as a candidate source and its `robots.txt` explicitly disallows
automated access — that's a hard no regardless of whether the automation runs through
`requests` or a full browser; the technique doesn't change what the site owner has said.

## Testing

Every source in `agents/lead_sources.py` has been tested against realistic sample data
matching each site's real response structure (verified by fetching each site directly
before writing the parser), plus a full end-to-end run of `discover → dedupe → draft →
approve → send` across all five free sources at once. Run your own test with:
```bash
python freelance_pipeline.py discover "python developer" --platforms remoteok weworkremotely workingnomads freelancermap guru
python freelance_pipeline.py review
```

## Advanced features

**CRM sync.** Every newly-discovered lead is pushed to your CRM automatically via
`agents/crm_agent.py`, which already supports HubSpot, Pipedrive, Zoho, and Salesforce.
Set `CRM_PROVIDER` and the matching API key/token in `.env` — with no credentials set,
it dry-runs and logs what it would have sent, so the rest of the pipeline still works
while you're setting things up. The CRM record id is saved back onto the local lead so
the two stay linked.

**Lead scoring.** Each lead gets a score: +1 per search keyword matched in the title or
description, +2 if a budget/rate is mentioned (a serious client states one), +1 if a
direct contact email was captured. `review` and `report` sort by this automatically.
Use `--min-score N` on `discover` to stop drafting outreach for low-relevance leads —
they're still tracked (so they're never re-fetched and re-scored) but marked
`low_priority` instead of cluttering your review queue.

**Budget extraction.** `extract_budget()` pulls dollar amounts, ranges, and rate types
("$500", "$44 - $54", "$25/hr", "Fixed Price", "Hourly") straight out of each listing's
text, shown next to the score in `review` and `report`.

**Reply detection.** `check-replies` reads your inbox (via `agents/email_agent.py`,
IMAP) and automatically marks any lead whose subject line matches an incoming reply as
`replied` — no manual bookkeeping.

**Multi-stage auto-follow-up.** `follow-up` sends an escalating three-touch sequence to
any lead that went `sent` with no reply: a day-3 nudge, a day-7 second touch, and a
day-14 final note — each with a distinct tone, each sent once, tracked via
`followed_up_at` so nobody gets double-messaged.

**Funnel reporting.** `report` shows the full pipeline funnel (new → low_priority →
drafted → approved → sent → replied → won/lost), your reply rate, a breakdown of which
source is producing the most leads, and your top 5 still-open leads by score.

**CSV export.** `export leads_backup.csv` dumps every tracked lead and its full history
for backup or analysis in a spreadsheet.

**Tailored outreach.** Drafts now pull real detail out of each listing instead of being
generic: the actual budget if one was stated, plus a real sentence from the project
description (skipping over sentences that are just the price/type label) so the message
reads like you read the posting, not like a template.

**Fuzzy duplicate detection.** Exact dedupe (by URL/email) misses it when the same
project gets reposted to a second board under a slightly different title. `find_similar()`
compares new leads against active leads from the last 30 days using title similarity —
requiring both a high similarity score *and* a matching company name, so it doesn't
false-positive on generic recurring titles like "Python Developer Needed" from unrelated
clients.

**Win/loss tracking.** `mark-won <id>` and `mark-lost <id> --reason "..."` let you close
the loop on what happened. `report` then shows a win-rate breakdown by source, so you
can see which boards are actually converting into paid work, not just which ones produce
the most volume.

**Honest caveat on freelancermap:** unlike the JSON/RSS sources above, this one parses real
HTML off their public projects page, since they don't publish a JSON API for free accounts.
Title and project-URL extraction is solid — every project link on the site follows the
pattern `/project/<slug>`, which is what the parser targets. Company-name extraction is a
best-effort heuristic (nearest preceding text node) and may occasionally come back blank or
slightly off if their page layout changes; title/URL will keep working even if that happens.
It's also the most likely of the free sources to need a selector update if freelancermap
redesigns their site, since HTML scrapers are more fragile than JSON/RSS feeds by nature.

**Upwork, stated plainly:** their public RSS feed was discontinued in August 2024, and there
is no public, no-login way to pull their listings anymore — for anyone, not just here. The
official API (partner-approval required) is the only remaining legitimate route. Automating
a logged-in Upwork session to work around this breaks their ToS and risks account suspension,
so that route isn't offered.

Any source without credentials configured just dry-runs (logs and returns
no results) so the rest of the pipeline still runs fine.

### Usage
```bash
# 1. Find leads + auto-draft outreach for each new one (dupes are skipped)
python freelance_pipeline.py discover "python automation" --platforms freelancer upwork web fiverr

# 2. Review what's waiting for your sign-off
python freelance_pipeline.py review

# 3. Approve + send one
python freelance_pipeline.py approve 3

# 4. Or approve everything pending
python freelance_pipeline.py approve-all

# 5. Check overall pipeline status
python freelance_pipeline.py status
```

Leads move through: `new -> drafted -> approved -> sent -> (replied/won/lost, set manually as deals progress)`.
Email sending goes through `EmailAgent`, which dry-runs (logs instead of
sending) until `EMAIL_ADDRESS`/`EMAIL_PASSWORD` are set in `.env` — so you
can test the whole flow safely before connecting a real inbox.

**A note on outreach itself:** even with valid contact emails, unsolicited
commercial email is subject to laws like CAN-SPAM/GDPR depending on where
your leads are — keep a working unsubscribe path and don't misrepresent
who's sending. When a lead has no direct email (most marketplace listings),
the draft is meant to be pasted into that platform's own messaging/bid
system instead.
