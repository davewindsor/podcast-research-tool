#!/usr/bin/env python3
"""
Podcast Research Tool
---------------------
Give it a topic, it builds a structured research pack for a podcast episode:
overview, timeline, key facts, flagged claims (stuff you must verify before
saying it on air), discussion angles and sources.

No API keys. No paid services. It pulls from Wikipedia's free public API
using only the Python standard library, so it runs anywhere Python 3 runs.

Usage:
    python research.py "Pollock twins"
    python research.py "Max Headroom signal hijacking" --out packs/
    python research.py "Eastern Conference Records" --related 15

The pack is written as a Markdown file you can read, print or feed into
whatever you use to script your episodes.
"""

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime

API = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "PodcastResearchTool/1.0 (personal research use)"}

# Words that mark a claim as shaky. Anything carrying one of these gets
# flagged in the pack so it is never read out on air as settled fact.
HEDGE_WORDS = [
    "allegedly", "reportedly", "claimed", "claims", "believed to be",
    "rumoured", "rumored", "said to be", "supposedly", "apparently",
    "it is thought", "some say", "according to some", "disputed",
    "unverified", "myth", "legend has it",
]

MONTHS = (
    "January|February|March|April|May|June|July|August|September|"
    "October|November|December"
)
DATE_RE = re.compile(
    rf"\b(\d{{1,2}})\s+({MONTHS})\s+(\d{{4}})\b"          # 12 March 1994
    rf"|\b({MONTHS})\s+(\d{{1,2}}),?\s+(\d{{4}})\b"        # March 12, 1994
    rf"|\b({MONTHS})\s+(\d{{4}})\b"                        # March 1994
)


def api_get(params):
    """One call to the Wikipedia API, returns parsed JSON."""
    params = dict(params, format="json")
    url = API + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def resolve_title(topic):
    """Find the best-matching Wikipedia article title for a topic string."""
    data = api_get({
        "action": "opensearch",
        "search": topic,
        "limit": 5,
        "namespace": 0,
    })
    titles = data[1] if len(data) > 1 else []
    if titles:
        return titles[0], titles
    # Fallback: full-text search, which catches topics whose article title
    # does not closely match the words typed.
    data = api_get({
        "action": "query",
        "list": "search",
        "srsearch": topic,
        "srlimit": 5,
        "srnamespace": 0,
    })
    hits = data.get("query", {}).get("search", [])
    titles = [h["title"] for h in hits]
    if not titles:
        return None, []
    return titles[0], titles


def fetch_article(title):
    """Fetch the plain-text extract, summary and outgoing links of a page."""
    data = api_get({
        "action": "query",
        "prop": "extracts|info",
        "explaintext": 1,
        "inprop": "url",
        "titles": title,
        "redirects": 1,
    })
    pages = data["query"]["pages"]
    page = next(iter(pages.values()))
    if "missing" in page:
        return None
    text = page.get("extract", "")
    # The references / further reading tail is citation noise - dates in it
    # are publication dates of sources, not events in the story.
    for marker in ("== References ==", "== Further reading ==",
                   "== See also ==", "== Notes ==", "== Bibliography =="):
        cut = text.find(marker)
        if cut != -1:
            text = text[:cut]
    text = re.sub(r"==+[^=]+==+", " ", text)
    links_data = api_get({
        "action": "query",
        "prop": "links",
        "titles": title,
        "pllimit": "max",
        "plnamespace": 0,
    })
    link_pages = links_data["query"]["pages"]
    link_page = next(iter(link_pages.values()))
    links = [l["title"] for l in link_page.get("links", [])]
    return {
        "title": page["title"],
        "url": page.get("fullurl", ""),
        "text": text,
        "links": links,
    }


def split_sentences(text):
    """Rough sentence splitter, good enough for encyclopaedia prose."""
    text = re.sub(r"\s+", " ", text)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", text)
    return [p.strip() for p in parts if len(p.strip()) > 30]


def extract_timeline(text):
    """Pull dated events out of the article text, in date order."""
    events = []
    seen = set()
    month_num = {name: i + 1 for i, name in enumerate(
        ["January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"])}
    for sentence in split_sentences(text):
        for m in DATE_RE.finditer(sentence):
            if m.group(3):      # 12 March 1994
                day, mon, year = int(m.group(1)), m.group(2), int(m.group(3))
            elif m.group(6):    # March 12, 1994
                mon, day, year = m.group(4), int(m.group(5)), int(m.group(6))
            else:               # March 1994
                mon, day, year = m.group(7), 1, int(m.group(8))
            key = (year, month_num[mon], day, sentence[:60])
            if key in seen:
                continue
            seen.add(key)
            events.append((year, month_num[mon], day, sentence))
    events.sort(key=lambda e: (e[0], e[1], e[2]))
    return events


def flag_claims(text):
    """Sentences that must be verified before being stated on air."""
    flagged = []
    for sentence in split_sentences(text):
        low = sentence.lower()
        hits = [w for w in HEDGE_WORDS if w in low]
        big_number = re.search(r"\b\d{1,3}(,\d{3})+\b|\b\d+\s*(million|billion)\b",
                               sentence)
        if hits or big_number:
            reason = []
            if hits:
                reason.append("hedged wording: " + ", ".join(sorted(set(hits))))
            if big_number:
                reason.append("big number - check the figure")
            flagged.append((sentence, "; ".join(reason)))
    return flagged


def build_pack(topic, max_related):
    title, candidates = resolve_title(topic)
    if not title:
        return None, f"No Wikipedia article found for '{topic}'."
    article = fetch_article(title)
    if not article:
        return None, f"Article '{title}' could not be loaded."

    text = article["text"]
    paragraphs = [p.strip() for p in text.split("\n") if len(p.strip()) > 80]
    overview = paragraphs[:3]
    timeline = extract_timeline(text)
    flagged = flag_claims(text)

    # Key facts: the opening sentences of the article, the most-checked part.
    lead = split_sentences("\n".join(paragraphs[:2]))[:8]

    # Related topics: outgoing links, minus the housekeeping ones.
    skip = ("List of", "Index of", "Wikipedia", "Category:", "ISBN", "ISSN")
    related = [l for l in article["links"]
               if not l.startswith(skip) and len(l) > 2][:max_related]

    now = datetime.now().strftime("%d %B %Y")
    lines = []
    lines.append(f"# Research Pack: {article['title']}")
    lines.append("")
    lines.append(f"*Generated {now} by the Podcast Research Tool. "
                 f"Source article: {article['url']}*")
    lines.append("")
    lines.append("## Overview")
    lines.append("")
    for p in overview:
        lines.append(p)
        lines.append("")
    lines.append("## Key Facts (from the article lead)")
    lines.append("")
    for fact in lead:
        lines.append(f"- {fact}")
    lines.append("")
    lines.append(f"## Timeline ({len(timeline)} dated events found)")
    lines.append("")
    if timeline:
        for year, mon, day, sentence in timeline:
            stamp = datetime(year, mon, day).strftime("%d %b %Y")
            lines.append(f"- **{stamp}** - {sentence}")
    else:
        lines.append("- No full dates found in the article text. "
                     "Timeline needs manual research.")
    lines.append("")
    lines.append(f"## Flagged Claims - VERIFY BEFORE SAYING ON AIR "
                 f"({len(flagged)})")
    lines.append("")
    lines.append("These came out of the source text carrying hedged wording "
                 "or big numbers. They may be true, but they are not settled "
                 "fact until checked against a second source.")
    lines.append("")
    if flagged:
        for sentence, reason in flagged:
            lines.append(f"- {sentence}")
            lines.append(f"  - *Flag: {reason}*")
    else:
        lines.append("- None detected by the automatic scan. Still check "
                     "anything surprising by hand.")
    lines.append("")
    lines.append("## Discussion Angles")
    lines.append("")
    lines.append("- What is the strongest version of the mainstream "
                 "explanation, and where does it creak?")
    lines.append("- Which of the flagged claims does the episode's take "
                 "depend on most? Verify that one first.")
    if timeline:
        lines.append("- The timeline has a turning point worth slowing down "
                     "for - find the moment everything changed and build "
                     "the middle of the episode around it.")
    lines.append("- What would a sceptic say? Steelman them, then answer.")
    lines.append("- What is the human story underneath the facts - who "
                 "wanted what, and what did it cost them?")
    lines.append("")
    lines.append("## Related Topics (for follow-up episodes / context)")
    lines.append("")
    for r in related:
        lines.append(f"- {r}")
    lines.append("")
    lines.append("## Sources")
    lines.append("")
    lines.append(f"- Wikipedia: {article['title']} - {article['url']}")
    if len(candidates) > 1:
        lines.append("- Other candidate articles the search returned: "
                     + ", ".join(candidates[1:]))
    lines.append("")
    lines.append("---")
    lines.append("*Rule of the house: facts get verified, unverified "
                 "material gets called out in the episode. This pack is a "
                 "starting point, not a script.*")
    lines.append("")
    return "\n".join(lines), None


def main():
    parser = argparse.ArgumentParser(
        description="Build a podcast research pack for a topic.")
    parser.add_argument("topic", help="The topic to research, in quotes.")
    parser.add_argument("--out", default="packs",
                        help="Folder to write the pack into (default: packs/)")
    parser.add_argument("--related", type=int, default=20,
                        help="How many related topics to list (default: 20)")
    args = parser.parse_args()

    pack, error = build_pack(args.topic, args.related)
    if error:
        print(f"Error: {error}", file=sys.stderr)
        return 1

    import os
    os.makedirs(args.out, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", args.topic.lower()).strip("-")
    path = os.path.join(args.out, f"{slug}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(pack)
    print(f"Pack written to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
