# Grant Finder Agent

An automated agent that discovers, scores, and delivers relevant grant opportunities
to researchers via weekly HTML email digests.

This is a clone of the Grant Finding Agent I developed for myself and labmates with all personal information removed. I created this after finding out about a grant last second and did not want to repeat that. 

## Architecture

```
grant_finder_agent/
├── assets/
│   └── Grant_Finder.png       # Mascot header image for email digests
├── config/
│   ├── profiles/              # One YAML file per researcher
│   │   ├── your_name.yaml     # Keywords, email, eligibility
│   │   └── TEMPLATE.yaml      # Copy this for new lab members
│   ├── sources.yaml           # Core grant source definitions
│   ├── custom_urls.yaml       # User-added grant page URLs
│   └── discovered_sources.yaml # Auto-discovered sources (cached)
├── src/
│   ├── sources/
│   │   ├── base.py            # Grant dataclass + abstract source base
│   │   ├── grants_gov.py      # Grants.gov API
│   │   ├── nsf.py             # NSF Awards API
│   │   ├── nih.py             # NIH Reporter API
│   │   ├── web_scraper.py     # Generic page scraper
│   │   └── email_inbox.py     # Newsletter parser
│   ├── filters.py             # Pre/post-scoring filters (expired, junk, dedup)
│   ├── scorer.py              # LLM relevance scoring (Claude Haiku 4.5)
│   ├── database.py            # SQLite dedup + send history
│   ├── emailer.py             # SMTP sender with dry-run mode
│   ├── report.py              # Tiered HTML email builder
│   └── web_discovery.py       # Auto-discover new grant sources (cached)
├── run_weekly.py              # Weekly pipeline entry point
├── run_search.py              # On-demand keyword search
├── setup_cron.sh              # Cron job installer
├── requirements.txt
└── .env.example
```

## How It Works

1. **Profile Loading** — Reads YAML profiles from `config/profiles/`. Each has
   weighted keywords, research summary, and eligibility filters.

2. **Source Discovery** — Optionally searches the web for new grant listing pages.
   Results are cached in `discovered_sources.yaml` with a 7-day TTL to avoid
   re-discovering the same URLs every run.

3. **Source Crawling** — Queries all sources in priority order:
   - Core scrapers: UF pages, society awards, zoo conservation funds
   - Custom URLs: User-added pages in `custom_urls.yaml`
   - Discovered URLs: Auto-found pages from web discovery
   - Federal APIs: Grants.gov, NSF, NIH Reporter

4. **Pre-Filtering** — Before any LLM calls, removes:
   - Expired grants (deadlines in the past)
   - Junk entries (generic labels, services, events, broken titles)
   - Near-duplicates (>80% title similarity)
   - Wrong-institution grants (Duke-only for a UF researcher, etc.)
   - This saves 40-70% of LLM scoring costs.

5. **LLM Scoring** — Each remaining grant is scored against the researcher
   profile using Claude Haiku 4.5 ($0.01 per ~10 grants). Returns 0-100
   confidence plus a one-line rationale.

6. **Post-Filtering** — Caps results to 40 grants maximum, sorted by
   deadline urgency then confidence score.

7. **Report Generation** — Builds a polished HTML email with:
   - Grant Finder mascot header
   - Summary stats (top picks, upcoming deadlines, available funding)
   - Tiered sections: Top Picks (≥75%), Good Matches (60-74%), Worth a Look (50-59%)
   - Deadline alert banner for grants due within 30 days
   - Color-coded match score badges

8. **Email Delivery** — Sends personalized digest to each researcher via SMTP.

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Copy and fill in your secrets
cp .env.example .env
# Edit .env with your API key and email credentials

# 3. Edit your researcher profile
nano config/profiles/your_name.yaml

# 4. Test with a dry run (no emails sent, preview saved)
python run_weekly.py --dry-run --profile your_name

# 5. On-demand search
python run_search.py --query "microbiome" --profile your_name

# 6. Full weekly pipeline
python run_weekly.py

# 7. (Optional) Install cron job
bash setup_cron.sh
```

## Adding Lab Members

```bash
cp config/profiles/TEMPLATE.yaml config/profiles/labmate.yaml
nano config/profiles/labmate.yaml
```

The weekly run automatically processes ALL profiles in `config/profiles/`.

## Adding Grant Sources

The easiest way to grow the agent's knowledge: edit `config/custom_urls.yaml`
and add any grant listing page URL. No code changes needed.

```yaml
my_new_source:
  description: "Brief description"
  urls:
    - "https://example.org/grants-page"
```

## Cost

| Component | Cost |
|-----------|------|
| Claude Haiku 4.5 scoring | ~$0.15-0.25/run (after pre-filtering) |
| Source discovery | ~$0.10/week (cached with 7-day TTL) |
| Federal APIs | Free |
| Web scraping | Free |
| Gmail SMTP | Free |
| **Estimated weekly total** | **~$0.25-0.35** |

*Pre-filtering typically saves 40-70% vs scoring every raw result.*

## Newsletter Inbox Setup

1. Create a dedicated Gmail (e.g. `yourlab.grants@gmail.com`)
2. Subscribe to: Grants.gov alerts, NSF newsletters, society award emails
3. Enable IMAP + generate an App Password
4. Add credentials to `.env`
5. Enable `newsletter_inbox` in `config/sources.yaml`

## GitHub Actions

The repo includes two workflows:

- **Weekly Grant Search** (`weekly_grants.yml`): Runs every Monday at 12:00 UTC.
  Requires repository secrets: `ANTHROPIC_API_KEY`, `SMTP_USER`, `SMTP_PASSWORD`.

- **On-Demand Search** (`search_grants.yml`): Manual trigger from the Actions tab.
