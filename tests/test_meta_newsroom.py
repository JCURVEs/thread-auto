"""Meta regional coverage and recovery without any LLM or network calls."""

import os
from datetime import datetime, timezone
from html import escape

import pytest
import requests

import main
import rss_collector
from article_dates import parse_date
from source_registry import SOURCE_REGISTRY


KOREA = "meta_newsroom_ko"
LAUNCH = "https://about.fb.com/ko/news/2026/12/meta-muse-launch-in-korea/"
PAYMENT = "https://about.fb.com/ko/news/2026/12/muse-partners-with-kakao-pay/"


def card(link, title, published="2026-12-15T17:47:23+09:00", updated="2026-12-22T09:00:00+09:00"):
    published_html = (
        f'<time class="entry-date published" datetime="{published}">Published</time>'
        if published else ""
    )
    return (
        f'<article><h3 class="entry-title"><a href="{escape(link, quote=True)}">{title}</a></h3>'
        f'{published_html}<time class="updated" datetime="{updated}">Updated</time>'
        '<p>Official announcement details.</p></article>'
    )


def mock_sources(monkeypatch, entries=(), html="", listing_error=False):
    monkeypatch.setattr(rss_collector, "fetch_feed", lambda url: rss_collector.make_mock_feed(list(entries)))

    class Response:
        content = html.encode("utf-8")

        def raise_for_status(self):
            pass

    def get(url, headers, timeout):
        assert url == SOURCE_REGISTRY[KOREA]["listing_url"]
        if listing_error:
            raise requests.Timeout("Newsroom temporarily unavailable")
        return Response()

    monkeypatch.setattr(requests, "get", get)


def collect():
    return rss_collector.fetch_feed_or_scrape(KOREA, SOURCE_REGISTRY[KOREA]["url"])


def test_korean_html_feed_falls_back_to_newsroom(monkeypatch):
    # Meta can return a login HTML page with HTTP 200 instead of XML.
    mock_sources(monkeypatch, html=card(LAUNCH, "Muse Korea launch"))
    monkeypatch.setattr(
        rss_collector, "fetch_feed",
        lambda url: rss_collector.feedparser.parse("<html><title>Log in</title></html>"),
    )
    entries = rss_collector.get_entries(collect())
    assert len(entries) == 1
    assert entries[0]["link"] == LAUNCH
    assert entries[0]["summary"] == "Official announcement details."


def test_listing_supplements_nonempty_rss_and_sorts_pinned_cards(monkeypatch):
    feed_entry = {"link": LAUNCH, "title": "Launch", "published": "2026-12-10T09:39:07+09:00"}
    mock_sources(monkeypatch, [feed_entry], html=(
        card(LAUNCH, "Pinned launch", "2026-12-10T09:39:07+09:00")
        + card(PAYMENT, "Kakao Pay integration")
    ))
    entries = rss_collector.get_entries(collect())
    assert [entry["link"] for entry in entries] == [PAYMENT, LAUNCH]
    assert entries[1]["title"] == "Launch"
    assert parse_date(entries[1]["published"]).date().isoformat() == "2026-12-10"


def test_duplicate_variants_keep_original_publication_date(monkeypatch):
    mock_sources(monkeypatch, [
        {"link": PAYMENT + "?amp=1&utm_source=social#top", "title": "Payment", "published": "2026-12-22"}
    ], html=card(PAYMENT, "Earlier publication"))
    entries = rss_collector.get_entries(collect())
    assert len(entries) == 1
    assert entries[0]["link"] == PAYMENT
    assert parse_date(entries[0]["published"]).date().isoformat() == "2026-12-15"


@pytest.mark.parametrize("link", [
    "https://example.com/ko/news/2026/12/not-meta/",
    "https://about.fb.com.evil.test/ko/news/2026/12/not-meta/",
    "https://user@about.fb.com/ko/news/2026/12/not-meta/",
    "https://about.fb.com:invalid/ko/news/2026/12/not-meta/",
    "https://about.fb.com/ko/news/",
    "https://about.fb.com/news/tag/ai/",
    "javascript:alert(1)",
])
def test_nonarticle_and_foreign_links_are_rejected(monkeypatch, link):
    mock_sources(monkeypatch, html=card(link, "Not a Meta article"))
    assert collect() is None


@pytest.mark.parametrize("published", ["", "not a date", "December 2026"])
def test_missing_publication_date_never_uses_update_or_collection_date(monkeypatch, published):
    mock_sources(monkeypatch, html=card(PAYMENT, "Undated", published))
    assert collect() is None


def test_rss_survives_listing_failure(monkeypatch):
    mock_sources(monkeypatch, [
        {"link": PAYMENT, "title": "Payment", "published": "2026-12-15"}
    ], listing_error=True)
    assert rss_collector.get_entries(collect())[0]["link"] == PAYMENT


def test_both_sources_failing_is_not_reported_as_empty_success(monkeypatch):
    mock_sources(monkeypatch, listing_error=True)
    assert collect() is None


def test_meta_pipeline_checks_more_than_first_five_entries(monkeypatch):
    feed = rss_collector.make_mock_feed([
        {"title": f"Article {i}"} for i in range(25)
    ])
    checked = []
    monkeypatch.setattr(main, "ENTRIES_PER_SOURCE", 5)
    monkeypatch.setattr(main, "fetch_feed_or_scrape", lambda *args: feed)
    monkeypatch.setattr(main, "process_single_entry", lambda entry, *args: checked.append(entry) or False)
    main.process_single_source(KOREA, SOURCE_REGISTRY[KOREA]["url"], None, "unused")
    assert len(checked) == 20


def test_old_korean_launch_does_not_bypass_age_filter(monkeypatch):
    monkeypatch.setattr(main, "is_duplicate", lambda url: False)
    monkeypatch.setattr(main, "MAX_ARTICLE_AGE_HOURS", 48)
    monkeypatch.setattr(main, "fetch_article_published_date", lambda url: pytest.fail("Old story fetched"))
    result = main.process_single_entry(
        {"link": LAUNCH, "title": "Historical launch", "published": "2000-12-10"},
        KOREA, None, "unused",
    )
    assert result is False


@pytest.mark.skipif(os.environ.get("META_NEWSROOM_LIVE_TEST") != "1", reason="Opt-in read-only network check")
@pytest.mark.parametrize("source_name", ["meta_ai", "meta_newsroom", KOREA])
def test_live_meta_newsroom(source_name):
    config = SOURCE_REGISTRY[source_name]
    feed = rss_collector.fetch_feed_or_scrape(source_name, config["url"])
    entries = rss_collector.get_entries(feed, count=20)
    assert entries, f"No articles recovered for {source_name}"
    dates = [parse_date(entry["published"]) for entry in entries]
    assert all(dates)
    assert dates == sorted(dates, reverse=True)
    print(f"\n{source_name}: {len(entries)} dated articles")
    if source_name == KOREA:
        by_url = {entry["link"]: entry for entry in entries}
        # The exact regression reported by the user, not a synthetic live fixture.
        assert LAUNCH in by_url
        assert PAYMENT in by_url
        assert parse_date(by_url[LAUNCH]["published"]).date().isoformat() == "2026-12-10"
        assert parse_date(by_url[PAYMENT]["published"]).date().isoformat() == "2026-12-15"
    now = datetime.now(timezone.utc)
    for entry in entries[:5]:
        print(entry["published"], entry["title"], entry["link"])
    assert all(date <= now for date in dates)


@pytest.mark.skipif(os.environ.get("META_NEWSROOM_LIVE_TEST") != "1", reason="Opt-in read-only network check")
def test_live_latest_meta_article_has_matching_date_and_body():
    config = SOURCE_REGISTRY["meta_ai"]
    feed = rss_collector.fetch_feed_or_scrape("meta_ai", config["url"])
    latest = rss_collector.get_entries(feed, count=1)[0]
    page_date = rss_collector.fetch_article_published_date(latest["link"])
    body = rss_collector.fetch_article_content(latest["link"])
    assert page_date is not None
    assert page_date.date() == parse_date(latest["published"]).date()
    assert len(body) >= 200
    assert not body.startswith("본문 추출 실패")
    print("\nLatest Meta article verified:", latest["title"], page_date.isoformat(), len(body))
