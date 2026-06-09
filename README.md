# SaaS Directory Discovery Engine

An automated B2B SaaS lead discovery engine built with Python, n8n, and HubSpot.

## What it does

- Scrapes leads from multiple unconventional public sources:
  - Product Hunt (GraphQL API) — founders actively launching sales/GTM tools
  - GitHub (REST API) — contributors to open-source GTM infrastructure
  - Indie Hackers — B2B SaaS builders discussing growth
  - Capterra — buyers actively evaluating sales intelligence software
- Filters out non-human accounts, bots, and low-quality leads
- Generates a personalised outreach hook per lead based on their source signal
- Pushes all qualified leads to HubSpot automatically via n8n webhook

## Output

A clean CSV with the following columns:
- name, company, title, email
- source (which platform the lead came from)
- source_signal (why this person is relevant)
- personalization_hook (ready-to-use outreach opener)

## How to run

1. Clone the repo
2. Copy `.env.example` to `.env` and add your Product Hunt API token
3. Install dependencies: `pip install -r requirements.txt`
4. Run: `python discover.py`
5. Leads are saved to `discovered_leads.csv` and pushed to HubSpot via n8n

## Tech stack

- Python (requests, BeautifulSoup, dataclasses)
- Product Hunt GraphQL API
- GitHub REST API
- n8n (webhook automation)
- HubSpot CRM

## Next steps (production)

- Email enrichment via Clay or Apollo before HubSpot push
- ICP scoring layer (like Project 1)
- Scheduling via cron to run daily

## Built by

Rebecca Akparanta — GTM Engineer
Portfolio: rebeccaakparanta.vercel.app
