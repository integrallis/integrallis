#!/usr/bin/env python3
"""Build the site's article data from Brian Sam-Bodden's public Medium RSS feed."""

from __future__ import annotations

import argparse
import html
import json
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path

DEFAULT_FEED = "https://medium.com/feed/@bsbodden_68805"
DEFAULT_OUTPUT = Path("docs/assets/data/articles.json")
CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}encoded"


class TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def text_content(markup: str) -> str:
    parser = TextExtractor()
    parser.feed(markup)
    text = html.unescape(" ".join(parser.parts))
    return re.sub(r"\s+", " ", text).strip()


def excerpt_from(markup: str, limit: int = 210) -> str:
    paragraphs = re.findall(r"<p(?:\s[^>]*)?>(.*?)</p>", markup, flags=re.I | re.S)
    candidates = [text_content(paragraph) for paragraph in paragraphs]
    excerpt = next((value for value in candidates if len(value) >= 90), "")
    if not excerpt:
        excerpt = text_content(markup)
    if len(excerpt) <= limit:
        return excerpt
    shortened = excerpt[: limit + 1].rsplit(" ", 1)[0]
    return f"{shortened}…"


def clean_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


def category_for(categories: list[str]) -> str:
    normalized = {category.lower() for category in categories}
    if normalized & {"java", "spring-ai", "spring-boot", "object-storage"}:
        return "Java AI"
    if normalized & {"langgraph", "langgoap", "ai-agent"}:
        return "Agents"
    if normalized & {"agentic-code-generation", "code-quality-tools", "agentic-coding"}:
        return "Agentic coding"
    return categories[0].replace("-", " ").title() if categories else "Field notes"


def parse_feed(xml_bytes: bytes) -> list[dict[str, str]]:
    root = ET.fromstring(xml_bytes)
    articles: list[dict[str, str]] = []

    for item in root.findall("./channel/item"):
        title = (item.findtext("title") or "").strip()
        url = clean_url((item.findtext("link") or "").strip())
        raw_date = (item.findtext("pubDate") or "").strip()
        content = item.findtext(CONTENT_NS) or ""
        categories = [node.text.strip() for node in item.findall("category") if node.text]
        if not title or not url or not raw_date:
            continue

        published = parsedate_to_datetime(raw_date)
        articles.append(
            {
                "title": title,
                "url": url,
                "published": published.date().isoformat(),
                "dateLabel": f"{published.strftime('%b')} {published.day}, {published.year}",
                "category": category_for(categories),
                "excerpt": excerpt_from(content),
            }
        )

    return sorted(articles, key=lambda item: datetime.fromisoformat(item["published"]), reverse=True)


ARTICLES_PAGE = Path("docs/writing.html")
GRID_OPEN = '<div class="article-grid" data-articles>'
GRID_CLOSE = "</div>"


def card_markup(article: dict[str, str]) -> str:
    """One static card, matching what hydrateArticles() builds client-side."""
    return (
        f'<a class="article-card" href="{html.escape(article["url"], quote=True)}" '
        f'target="_blank" rel="noopener">'
        f'<div class="article-meta"><span>{html.escape(article["category"])}</span>'
        f'<time datetime="{html.escape(article["published"])}">'
        f'{html.escape(article["dateLabel"])}</time></div>'
        f'<h3>{html.escape(article["title"])}</h3>'
        f'<p>{html.escape(article["excerpt"])}</p>'
        f'<span class="read-article">Read article <b>\u2197</b></span></a>'
    )


def sync_static_cards(articles: list[dict[str, str]], page: Path) -> bool:
    """Keep the no-JS fallback in writing.html in step with the feed.

    The grid is replaced client-side when articles.json loads; without this the
    static cards drift and visitors without JS see a stale subset.
    """
    if not page.exists():
        return False
    markup = page.read_text()
    start = markup.find(GRID_OPEN)
    if start == -1:
        return False
    body_start = start + len(GRID_OPEN)
    end = markup.find("\n            " + GRID_CLOSE, body_start)
    if end == -1:
        return False
    cards = "".join(
        "\n                " + card_markup(article) for article in articles[:12]
    )
    updated = markup[:body_start] + cards + markup[end:]
    if updated == markup:
        return False
    page.write_text(updated)
    return True


SCHEMA_OPEN = '<script type="application/ld+json" data-article-schema>'
SCHEMA_CLOSE = "</script>"


def article_schema(articles: list[dict[str, str]]) -> str:
    """ItemList of the published articles, for the Blog page's structured data."""
    items = [
        {
            "@type": "ListItem",
            "position": index,
            "item": {
                "@type": "BlogPosting",
                "headline": article["title"],
                "url": article["url"],
                "datePublished": article["published"],
                "description": article["excerpt"],
                "author": {"@type": "Person", "name": "Brian Sam-Bodden"},
                "publisher": {
                    "@type": "Organization",
                    "name": "Integrallis Software, LLC",
                    "url": "https://integrallis.com",
                },
            },
        }
        for index, article in enumerate(articles, start=1)
    ]
    payload = {
        "@context": "https://schema.org",
        "@type": "ItemList",
        "name": "Articles by Integrallis",
        "itemListOrder": "https://schema.org/ItemListOrderDescending",
        "numberOfItems": len(items),
        "itemListElement": items,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def sync_article_schema(articles: list[dict[str, str]], page: Path) -> bool:
    """Keep the Blog page's ItemList in step with the feed.

    Hand-maintained article schema goes stale the moment a post is published,
    which is worse than none at all: it tells search engines the list is
    complete when it is not. Deriving it here makes drift impossible.
    """
    if not page.exists():
        return False
    markup = page.read_text()
    start = markup.find(SCHEMA_OPEN)
    if start == -1:
        return False
    body_start = start + len(SCHEMA_OPEN)
    end = markup.find(SCHEMA_CLOSE, body_start)
    if end == -1:
        return False
    body = "\n" + "\n".join("    " + line for line in article_schema(articles[:12]).split("\n")) + "\n    "
    updated = markup[:body_start] + body + markup[end:]
    if updated == markup:
        return False
    page.write_text(updated)
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--feed", default=DEFAULT_FEED)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--page", type=Path, default=ARTICLES_PAGE)
    args = parser.parse_args()

    request = urllib.request.Request(args.feed, headers={"User-Agent": "integrallis.com article sync"})
    with urllib.request.urlopen(request, timeout=30) as response:
        articles = parse_feed(response.read())

    if not articles:
        raise SystemExit("Medium feed returned no articles; preserving the existing data file")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(articles[:12], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote {len(articles[:12])} articles to {args.output}")

    if sync_static_cards(articles, args.page):
        print(f"Refreshed the no-JS fallback cards in {args.page}")
    else:
        print(f"Fallback cards in {args.page} already current")

    if sync_article_schema(articles, args.page):
        print(f"Refreshed the article schema in {args.page}")
    else:
        print(f"Article schema in {args.page} already current")


if __name__ == "__main__":
    main()
