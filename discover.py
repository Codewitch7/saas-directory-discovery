#!/usr/bin/env python3
"""SaaS Directory Discovery Engine — finds B2B SaaS leads from unconventional public sources."""

import csv
import json
import os
import re
import time
from dataclasses import asdict, dataclass
from dataclasses import fields as dc_fields

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

MAX_PER_SOURCE = 20
MAX_PER_REPO = 5          # spread GitHub cap across repos
OUTPUT_FILE = "discovered_leads.csv"

N8N_WEBHOOK_URL = "https://tryouts.app.n8n.cloud/webhook/icp-pipeline"

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
}

session = requests.Session()
session.headers.update(BROWSER_HEADERS)

# Words that indicate a name is a product/company, not a human
_NON_HUMAN_KEYWORDS = [
    "ai", "app", "hub", "bot", "io", "inc", "llc", "ltd", "directory",
    "analytics", "platform", "software", "tool", "tools", "solutions",
    "technologies", "tech", "labs", "studio", "agency", "group", "team",
    "network", "media", "digital", "ventures", "capital", "pro", "hq",
    "api", "saas", "crm", "erp", "sdk", "gpt", "extension", "extensions",
]

# Title fragments that indicate low-quality / non-ICP leads
_JUNK_TITLE_FRAGMENTS = [
    "self taught", "i build stuff", "individual", "12 pass", "student",
    "learning", "just building", "building things", "hobbyist",
]

_HUMAN_NAME_RE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ'-]+(\s[A-Za-zÀ-ÖØ-öø-ÿ'-]+)+$")


def is_human_name(name: str) -> bool:
    """Return True only if the name looks like a real person's name."""
    if not name or len(name) < 4:
        return False
    if not _HUMAN_NAME_RE.match(name.strip()):
        return False
    words = [w.lower() for w in name.split()]
    if any(kw in words for kw in _NON_HUMAN_KEYWORDS):
        return False
    if name == name.upper():
        return False
    return True


@dataclass
class Lead:
    name: str
    company: str
    title: str
    email: str
    source: str
    source_signal: str
    personalization_hook: str


# ---------------------------------------------------------------------------
# NEW: Quality filter — drops low-signal leads before output/push
# ---------------------------------------------------------------------------

def quality_filter(leads: list[Lead]) -> list[Lead]:
    """Drop leads that are clearly low-quality or non-ICP."""
    filtered = []
    dropped = 0
    for lead in leads:
        title_lower = lead.title.lower()

        # Drop if title contains junk fragments
        if any(frag in title_lower for frag in _JUNK_TITLE_FRAGMENTS):
            dropped += 1
            continue

        # Drop Product Hunt leads with no title AND no company
        if lead.source == "product_hunt" and not lead.title and not lead.company:
            dropped += 1
            continue

        filtered.append(lead)

    print(f"[quality_filter] Kept {len(filtered)} leads, dropped {dropped}")
    return filtered


# ---------------------------------------------------------------------------
# NEW: Push leads to n8n webhook (same endpoint as Project 1)
# ---------------------------------------------------------------------------

def push_to_webhook(leads: list[Lead]) -> None:
    """Send each lead to the n8n webhook so it flows into HubSpot."""
    print(f"\n[webhook] Pushing {len(leads)} leads to n8n...")
    success = 0
    failed = 0

    for lead in leads:
        payload = asdict(lead)
        # Fill placeholder email so HubSpot can create the contact
        if not payload["email"]:payload["email"] = f"{lead.name.lower().replace(' ', '.')}@discovered-leads.com"        # Map fields so n8n/HubSpot recognises them (same shape as Project 1)
        payload["firstname"] = lead.name.split()[0] if lead.name else ""
        payload["lastname"] = " ".join(lead.name.split()[1:]) if len(lead.name.split()) > 1 else ""
        payload["jobtitle"] = lead.title
        payload["icp_score"] = "Unscored"          # discovery leads — not yet scored
        payload["score_breakdown"] = lead.source_signal
        payload["outreach_angle"] = lead.personalization_hook

        try:
            resp = requests.post(
                N8N_WEBHOOK_URL,
                json=payload,
                timeout=15,
            )
            if resp.status_code == 200:
                success += 1
            else:
                print(f"  [webhook] Failed for {lead.name}: HTTP {resp.status_code}")
                failed += 1
        except Exception as exc:
            print(f"  [webhook] Error for {lead.name}: {exc}")
            failed += 1

        time.sleep(0.3)   # gentle rate limit

    print(f"[webhook] Done — {success} pushed successfully, {failed} failed")


# ---------------------------------------------------------------------------
# Source 1: Product Hunt (GraphQL API)
# ---------------------------------------------------------------------------

_PH_QUERY = """
query GetMakers($topic: String!, $first: Int!) {
  posts(topic: $topic, first: $first, order: NEWEST) {
    edges {
      node {
        name
        tagline
        makers {
          name
          headline
          websiteUrl
        }
      }
    }
  }
}
"""


def scrape_product_hunt() -> list[Lead]:
    token = os.getenv("PRODUCT_HUNT_TOKEN")
    if not token:
        print(
            "[product_hunt] Skipped — PRODUCT_HUNT_TOKEN not set.\n"
            "  Get a free token: https://www.producthunt.com/v2/oauth/applications"
        )
        return []

    leads: list[Lead] = []
    seen: set[str] = set()

    for topic in ["sales", "marketing"]:
        if len(leads) >= MAX_PER_SOURCE:
            break
        try:
            resp = requests.post(
                "https://api.producthunt.com/v2/api/graphql",
                json={
                    "query": _PH_QUERY,
                    "variables": {"topic": topic, "first": 50},
                },
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                timeout=20,
            )
            resp.raise_for_status()
            data = resp.json()

            if "errors" in data:
                print(f"[product_hunt] API error for topic '{topic}': {data['errors']}")
                continue

            posts = data.get("data", {}).get("posts", {}).get("edges", [])
            for edge in posts:
                if len(leads) >= MAX_PER_SOURCE:
                    break
                post = edge.get("node", {})
                post_name = post.get("name", "")
                for maker in post.get("makers", []):
                    if len(leads) >= MAX_PER_SOURCE:
                        break
                    name = (maker.get("name") or "").strip()
                    if not is_human_name(name) or name in seen:
                        continue
                    seen.add(name)
                    leads.append(
                        Lead(
                            name=name,
                            company="",
                            title=(maker.get("headline") or "").strip(),
                            email="",
                            source="product_hunt",
                            source_signal=(
                                "Built or launched a sales/GTM tool on Product Hunt — "
                                "actively shipping in the revenue tech space"
                            ),
                            personalization_hook=(
                                f"Congrats on launching {post_name} on Product Hunt — "
                                "curious how you're thinking about outbound for it"
                            ),
                        )
                    )
            time.sleep(1)
        except Exception as exc:
            print(f"[product_hunt] Error for topic '{topic}': {exc}")

    print(f"[product_hunt] Found {len(leads)} leads")
    return leads


# ---------------------------------------------------------------------------
# Source 2: Indie Hackers (requests + BeautifulSoup, __NEXT_DATA__ parsing)
# ---------------------------------------------------------------------------


def scrape_indie_hackers() -> list[Lead]:
    leads: list[Lead] = []
    seen: set[str] = set()

    urls = [
        "https://www.indiehackers.com/group/saas",
        "https://www.indiehackers.com/products?tag=saas",
    ]

    for url in urls:
        if len(leads) >= MAX_PER_SOURCE:
            break
        try:
            resp = session.get(url, timeout=20)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            next_data_tag = soup.find("script", id="__NEXT_DATA__")
            if not next_data_tag:
                print(f"[indie_hackers] No __NEXT_DATA__ found at {url}")
                continue

            page_data = json.loads(next_data_tag.string)
            page_props = page_data.get("props", {}).get("pageProps", {})

            items = (
                page_props.get("posts")
                or page_props.get("products")
                or page_props.get("stories")
                or []
            )

            for item in items:
                if len(leads) >= MAX_PER_SOURCE:
                    break
                if not isinstance(item, dict):
                    continue
                user = item.get("user") or item.get("creator") or {}
                if not isinstance(user, dict):
                    continue
                name = (user.get("displayName") or user.get("name") or "").strip()
                if not is_human_name(name) or name in seen:
                    continue
                seen.add(name)

                product_name = (item.get("name") or item.get("title") or "").strip()
                hook = (
                    f"Saw {product_name} on Indie Hackers — what you're building caught my eye"
                    if product_name
                    else "Saw your post on Indie Hackers — your B2B SaaS journey caught my eye"
                )

                leads.append(
                    Lead(
                        name=name,
                        company="",
                        title="",
                        email="",
                        source="indie_hackers",
                        source_signal=(
                            "Actively building and discussing B2B SaaS growth "
                            "challenges on Indie Hackers"
                        ),
                        personalization_hook=hook,
                    )
                )

            time.sleep(1.5)
        except Exception as exc:
            print(f"[indie_hackers] Error fetching {url}: {exc}")

    print(f"[indie_hackers] Found {len(leads)} leads")
    return leads


# ---------------------------------------------------------------------------
# Source 3: GitHub (public REST API — capped per repo so all 4 repos contribute)
# ---------------------------------------------------------------------------

_GITHUB_REPOS = [
    ("PostHog", "posthog"),
    ("calcom", "cal.com"),
    ("airbytehq", "airbyte"),
    ("supabase", "supabase"),
]


def scrape_github() -> list[Lead]:
    leads: list[Lead] = []
    seen: set[str] = set()
    token = os.getenv("GITHUB_TOKEN")

    gh_headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        gh_headers["Authorization"] = f"Bearer {token}"

    for owner, repo in _GITHUB_REPOS:
        repo_leads = 0
        try:
            resp = requests.get(
                f"https://api.github.com/repos/{owner}/{repo}/contributors",
                params={"per_page": 50},
                headers=gh_headers,
                timeout=20,
            )
            resp.raise_for_status()
            contributors = resp.json()

            if not isinstance(contributors, list):
                print(f"[github] Unexpected response for {owner}/{repo}: {contributors}")
                continue

            for contributor in contributors:
                if repo_leads >= MAX_PER_REPO:
                    break
                if contributor.get("type") == "Bot":
                    continue
                login = contributor.get("login", "")
                if not login or login in seen:
                    continue

                time.sleep(0.5)
                user_resp = requests.get(
                    f"https://api.github.com/users/{login}",
                    headers=gh_headers,
                    timeout=15,
                )
                if user_resp.status_code != 200:
                    continue
                user = user_resp.json()

                name = (user.get("name") or "").strip()
                if not is_human_name(name):
                    continue
                seen.add(login)

                company = (user.get("company") or "").strip().lstrip("@")
                email = (user.get("email") or "").strip()

                leads.append(
                    Lead(
                        name=name,
                        company=company,
                        title="",
                        email=email,
                        source="github",
                        source_signal=(
                            "Active contributor to open-source GTM infrastructure — "
                            "technical buyer or builder in the revenue tooling space"
                        ),
                        personalization_hook=(
                            f"Noticed you're a contributor to {repo} — "
                            "we work with engineering-led GTM teams like yours"
                        ),
                    )
                )
                repo_leads += 1

        except Exception as exc:
            print(f"[github] Error for {owner}/{repo}: {exc}")

    print(f"[github] Found {len(leads)} leads")
    return leads


# ---------------------------------------------------------------------------
# Source 4: Capterra (requests + BeautifulSoup)
# ---------------------------------------------------------------------------


def _extract_capterra_reviews(
    rev_soup: BeautifulSoup,
    product_name: str,
    seen: set[str],
    leads: list[Lead],
) -> None:
    for script in rev_soup.find_all("script", type="application/ld+json"):
        if len(leads) >= MAX_PER_SOURCE:
            break
        try:
            ld = json.loads(script.string or "")
        except (json.JSONDecodeError, AttributeError):
            continue

        items = ld if isinstance(ld, list) else [ld]
        for item in items:
            if len(leads) >= MAX_PER_SOURCE:
                break
            reviews: list = []
            if item.get("@type") == "Review":
                reviews = [item]
            elif item.get("@type") in ("Product", "SoftwareApplication"):
                raw = item.get("review", [])
                reviews = raw if isinstance(raw, list) else [raw]

            for review in reviews:
                if len(leads) >= MAX_PER_SOURCE:
                    break
                author = review.get("author", {})
                if isinstance(author, str):
                    reviewer_name, title, company = author, "", ""
                else:
                    reviewer_name = (author.get("name") or "").strip()
                    title = (author.get("jobTitle") or "").strip()
                    works_for = author.get("worksFor") or {}
                    company = (
                        works_for.get("name", "") if isinstance(works_for, dict) else ""
                    ).strip()

                if not is_human_name(reviewer_name) or reviewer_name in seen:
                    continue
                seen.add(reviewer_name)
                leads.append(
                    Lead(
                        name=reviewer_name,
                        company=company,
                        title=title,
                        email="",
                        source="capterra",
                        source_signal=(
                            "Actively evaluating sales intelligence software on Capterra — "
                            "in-market for GTM tooling"
                        ),
                        personalization_hook=(
                            f"Saw you reviewed {product_name} on Capterra — "
                            "looks like you're evaluating options in the sales intelligence space"
                        ),
                    )
                )

    if len(leads) < MAX_PER_SOURCE:
        for block in rev_soup.find_all(
            attrs={"data-testid": lambda v: v and "review" in v.lower()}
        ):
            if len(leads) >= MAX_PER_SOURCE:
                break
            name_el = block.find(
                attrs={"data-testid": lambda v: v and "name" in v.lower()}
            )
            if not name_el:
                continue
            name = name_el.get_text(strip=True)
            if not is_human_name(name) or name in seen:
                continue
            seen.add(name)
            leads.append(
                Lead(
                    name=name,
                    company="",
                    title="",
                    email="",
                    source="capterra",
                    source_signal=(
                        "Actively evaluating sales intelligence software on Capterra — "
                        "in-market for GTM tooling"
                    ),
                    personalization_hook=(
                        f"Saw you reviewed {product_name} on Capterra — "
                        "looks like you're evaluating options in the sales intelligence space"
                    ),
                )
            )


def scrape_capterra() -> list[Lead]:
    leads: list[Lead] = []
    seen: set[str] = set()

    try:
        cat_resp = session.get(
            "https://www.capterra.com/sales-intelligence-software/",
            headers={**BROWSER_HEADERS, "Referer": "https://www.capterra.com/"},
            timeout=20,
        )
        cat_resp.raise_for_status()
    except Exception as exc:
        print(f"[capterra] Failed to load category page: {exc}")
        return []

    soup = BeautifulSoup(cat_resp.text, "html.parser")

    product_urls: list[str] = []
    for a in soup.find_all("a", href=True):
        href: str = a["href"]
        parts = href.strip("/").split("/")
        if (
            len(parts) >= 3
            and parts[0] == "p"
            and parts[1].isdigit()
            and href not in product_urls
        ):
            product_urls.append(
                f"https://www.capterra.com{href}"
                if href.startswith("/")
                else href
            )

    if not product_urls:
        print("[capterra] No product links found on category page — page may be JS-rendered")
        return []

    for product_url in product_urls[:10]:
        if len(leads) >= MAX_PER_SOURCE:
            break

        slug = product_url.rstrip("/").split("/")[-1]
        product_name = slug.replace("-", " ").title()

        reviews_url = product_url.rstrip("/") + "/reviews/"
        try:
            time.sleep(2)
            rev_resp = session.get(
                reviews_url,
                headers={**BROWSER_HEADERS, "Referer": product_url},
                timeout=20,
            )
            rev_resp.raise_for_status()
            rev_soup = BeautifulSoup(rev_resp.text, "html.parser")
            _extract_capterra_reviews(rev_soup, product_name, seen, leads)
        except Exception as exc:
            print(f"[capterra] Error fetching reviews for {product_name}: {exc}")

    print(f"[capterra] Found {len(leads)} leads")
    return leads


# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------


def deduplicate(leads: list[Lead]) -> list[Lead]:
    seen: set[tuple[str, str]] = set()
    result: list[Lead] = []
    for lead in leads:
        key = (lead.name.lower().strip(), lead.company.lower().strip())
        if key not in seen:
            seen.add(key)
            result.append(lead)
    return result


def prioritize_emails(leads: list[Lead]) -> list[Lead]:
    """Sort leads so those with emails appear first."""
    return sorted(leads, key=lambda l: (0 if l.email else 1))


def write_csv(leads: list[Lead], path: str) -> None:
    fieldnames = [f.name for f in dc_fields(Lead)]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for lead in leads:
            writer.writerow(asdict(lead))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    print("SaaS Directory Discovery Engine")
    print("=" * 40)

    scrapers = [
        ("Product Hunt", scrape_product_hunt),
        ("Indie Hackers", scrape_indie_hackers),
        ("GitHub", scrape_github),
        ("Capterra", scrape_capterra),
    ]

    all_leads: list[Lead] = []
    for label, fn in scrapers:
        print(f"\n[{label}] scraping...")
        try:
            leads = fn()
            all_leads.extend(leads)
        except Exception as exc:
            print(f"[{label}] Unexpected error: {exc}")

    all_leads = deduplicate(all_leads)
    all_leads = quality_filter(all_leads)       # NEW: drop low-signal leads
    all_leads = prioritize_emails(all_leads)
    write_csv(all_leads, OUTPUT_FILE)

    print(f"\n{'=' * 40}")
    print(f"Total unique leads: {len(all_leads)}")

    with_email = sum(1 for l in all_leads if l.email)
    print(f"Leads with email: {with_email}")

    source_counts: dict[str, int] = {}
    for lead in all_leads:
        source_counts[lead.source] = source_counts.get(lead.source, 0) + 1
    for src, count in sorted(source_counts.items()):
        print(f"  {src}: {count}")
    print(f"Output: {OUTPUT_FILE}")

    # NEW: push all filtered leads to n8n → HubSpot
    push_to_webhook(all_leads)


if __name__ == "__main__":
    main()