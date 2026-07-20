#!/usr/bin/env python3
"""
Scrape a Twitter user's tweets using browser-use + date-range search.
Usage: python3 scrape_tweets.py --handle naval --output ./data/all-original-tweets.json
"""

import json
import subprocess
import shutil
import sys
import time
import os
import argparse
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

SCROLL_PAUSE = 2
MAX_STALE_ROUNDS = 8
DEFAULT_XQUIK_BASE_URL = "https://xquik.com"
XQUIK_SEARCH_PATH = "/api/v1/x/tweets/search"

_BROWSER_USE = None


def find_browser_use():
    """Auto-detect browser-use binary. Guide user to install if not found."""
    path = shutil.which("browser-use")
    if path:
        return path
    # Check common install locations
    for candidate in [
        os.path.expanduser("~/.browser-use-env/bin/browser-use"),
        os.path.expanduser("~/.local/bin/browser-use"),
        "/usr/local/bin/browser-use",
    ]:
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    # Not found - print install instructions and exit
    print("ERROR: browser-use CLI not found.")
    print()
    print("Install it with:")
    print("  curl -fsSL https://browser-use.com/cli/install.sh | bash")
    print()
    print("After installation, restart your terminal and try again.")
    sys.exit(1)


def generate_date_ranges(interval_days, start_year=2009, end_date=None):
    """Generate date ranges with the given interval (in days) from start_year to today."""
    if end_date is None:
        end_date = datetime.now()
    ranges = []
    current = datetime(start_year, 1, 1)
    while current < end_date:
        if interval_days >= 28:
            # Monthly: jump to the 1st of next month
            next_date = current + timedelta(days=32)
            next_date = next_date.replace(day=1)
        else:
            next_date = current + timedelta(days=interval_days)
        if next_date > end_date:
            next_date = end_date
        ranges.append((current.strftime("%Y-%m-%d"), next_date.strftime("%Y-%m-%d")))
        current = next_date
    return ranges


def run_bu(cmd):
    global _BROWSER_USE
    if _BROWSER_USE is None:
        _BROWSER_USE = find_browser_use()
    result = subprocess.run(
        [_BROWSER_USE] + cmd,
        capture_output=True, text=True, timeout=30
    )
    return result.stdout.strip()


def get_xquik_api_key():
    return (
        os.environ.get("XQUIK_API_KEY")
        or os.environ.get("HERMES_TWEET_API_KEY")
        or ""
    ).strip()


def build_xquik_url(base_url, path, params):
    query = urllib.parse.urlencode(params)
    return f"{base_url.rstrip('/')}{path}?{query}"


def request_xquik_json(base_url, api_key, path, params):
    request = urllib.request.Request(
        build_xquik_url(base_url, path, params),
        headers={
            "Accept": "application/json",
            "X-API-Key": api_key,
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Xquik request failed: HTTP {exc.code} {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Xquik request failed: {exc.reason}") from exc


def first_list(value, keys):
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in keys:
        candidate = value.get(key)
        if isinstance(candidate, list):
            return candidate
        nested = first_list(candidate, keys)
        if nested:
            return nested
    return []


def first_value(value, keys):
    if not isinstance(value, dict):
        return ""
    for key in keys:
        candidate = value.get(key)
        if candidate not in (None, ""):
            return str(candidate)
    for child in value.values():
        if isinstance(child, dict):
            candidate = first_value(child, keys)
            if candidate:
                return candidate
    return ""


def normalize_tweet_time(value):
    if value == "":
        return ""
    try:
        timestamp = float(value)
    except (TypeError, ValueError):
        return str(value)
    if timestamp > 10_000_000_000:
        timestamp /= 1000
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_xquik_tweet(raw_tweet, handle):
    tweet_id = first_value(raw_tweet, ["id", "tweet_id", "tweetId", "rest_id"])
    text = first_value(raw_tweet, ["text", "full_text", "fullText", "content"])
    timestamp = first_value(
        raw_tweet,
        ["time", "created", "created_at", "createdAt", "date", "timestamp"],
    )
    url = first_value(raw_tweet, ["url", "tweet_url", "tweetUrl"])
    if not url and tweet_id:
        url = f"https://x.com/{handle}/status/{tweet_id}"
    return {
        "id": tweet_id,
        "text": text,
        "time": normalize_tweet_time(timestamp),
        "url": url,
        "likes": int(first_value(raw_tweet, ["likes", "like_count", "likeCount"]) or 0),
        "retweets": int(first_value(raw_tweet, ["retweets", "retweet_count", "retweetCount"]) or 0),
        "views": int(first_value(raw_tweet, ["views", "view_count", "viewCount"]) or 0),
    }


def find_next_cursor(response):
    return first_value(response, ["next_cursor", "nextCursor", "cursor"])


def search_xquik_tweets(handle, target, base_url, api_key):
    collected = {}
    cursor = ""
    query = f"from:{handle} -filter:replies"

    while len(collected) < target:
        params = {"q": query, "limit": min(100, target - len(collected))}
        if cursor:
            params["cursor"] = cursor

        response = request_xquik_json(base_url, api_key, XQUIK_SEARCH_PATH, params)
        tweets = first_list(response, ["tweets", "data", "items", "results"])
        if not tweets:
            break

        previous = len(collected)
        for raw_tweet in tweets:
            tweet = normalize_xquik_tweet(raw_tweet, handle)
            if tweet["id"] and tweet["text"]:
                collected[tweet["id"]] = tweet

        cursor = find_next_cursor(response)
        if not cursor or len(collected) == previous:
            break

    return collected


def make_js_extract(handle):
    return f'''
(() => {{
  const tweets = document.querySelectorAll('article[data-testid="tweet"]');
  const results = [];
  tweets.forEach(t => {{
    const textEl = t.querySelector('[data-testid="tweetText"]');
    const timeEl = t.querySelector('time');
    const linkEl = timeEl ? timeEl.closest('a') : null;
    const url = linkEl ? linkEl.href : '';
    if (!url || !url.includes('/{handle}/status/')) return;
    const idMatch = url.match(/status\\/(\\d+)/);
    const id = idMatch ? idMatch[1] : '';
    const text = textEl ? textEl.innerText : '';
    const time_str = timeEl ? timeEl.getAttribute('datetime') : '';
    results.push({{id, text, time: time_str, url, likes: 0, retweets: 0, views: 0}});
  }});
  return JSON.stringify(results);
}})()
'''


def extract_tweets(handle):
    output = run_bu(["eval", make_js_extract(handle)])
    for line in output.split('\n'):
        if line.startswith('result: '):
            return json.loads(line[len('result: '):])
    return []


def scroll_and_collect(all_tweets, handle):
    stale = 0
    round_num = 0
    while stale < MAX_STALE_ROUNDS:
        round_num += 1
        prev = len(all_tweets)
        try:
            tweets = extract_tweets(handle)
            for t in tweets:
                if t['id'] and t['id'] not in all_tweets:
                    all_tweets[t['id']] = t
        except Exception:
            stale += 1
            time.sleep(1)
            continue
        if len(all_tweets) == prev:
            stale += 1
        else:
            stale = 0
        run_bu(["scroll", "down", "--amount", "3000"])
        time.sleep(SCROLL_PAUSE)


def save(all_tweets, output_file):
    tweets_list = sorted(all_tweets.values(), key=lambda t: t.get('time', ''), reverse=True)
    output_directory = os.path.dirname(output_file)
    if output_directory:
        os.makedirs(output_directory, exist_ok=True)
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(tweets_list, f, ensure_ascii=False, indent=2)


def main():
    parser = argparse.ArgumentParser(description='Scrape tweets from a Twitter user')
    parser.add_argument('--handle', required=True, help='Twitter handle (without @)')
    parser.add_argument('--output', required=True, help='Output JSON file path')
    parser.add_argument('--target', type=int, default=3000, help='Target tweet count')
    parser.add_argument(
        '--backend',
        choices=['auto', 'browser', 'xquik'],
        default='auto',
        help='Tweet collection backend: auto uses Xquik when an API key is set, otherwise browser-use',
    )
    parser.add_argument(
        '--xquik-base-url',
        default=os.environ.get('XQUIK_BASE_URL', DEFAULT_XQUIK_BASE_URL),
        help='Xquik API base URL',
    )
    args = parser.parse_args()

    handle = args.handle.lstrip('@')
    all_tweets = {}
    api_key = get_xquik_api_key()
    use_xquik = args.backend == 'xquik' or (args.backend == 'auto' and bool(api_key))

    if args.backend == 'xquik' and not api_key:
        print("ERROR: XQUIK_API_KEY or HERMES_TWEET_API_KEY is required for --backend xquik.")
        sys.exit(1)

    # Load existing if present
    if os.path.exists(args.output):
        with open(args.output) as f:
            for t in json.load(f):
                all_tweets[t['id']] = t
        print(f"Loaded {len(all_tweets)} existing tweets")

    target = args.target
    print(f"Target: {target} tweets")

    if use_xquik:
        print(f"\nCollecting @{handle} tweets with Xquik...")
        try:
            all_tweets.update(search_xquik_tweets(handle, target, args.xquik_base_url, api_key))
        except RuntimeError as exc:
            print(f"ERROR: {exc}")
            sys.exit(1)
        save(all_tweets, args.output)
        print(f"Done! Total: {len(all_tweets)} tweets -> {args.output}")
        return

    # Phase 1: profile page scroll
    print(f"\nPhase 1: Scrolling profile page for @{handle}...")
    try:
        run_bu(["close"])
    except Exception:
        pass
    time.sleep(1)
    run_bu(["--profile", "Default", "open", f"https://x.com/{handle}"])
    time.sleep(4)
    scroll_and_collect(all_tweets, handle)
    save(all_tweets, args.output)
    print(f"  Profile scroll: {len(all_tweets)} tweets")

    if len(all_tweets) >= target:
        print(f"\nReached target {target}!")
        save(all_tweets, args.output)
        print(f"Done! Total: {len(all_tweets)} tweets -> {args.output}")
        return

    # Phase 2: date-range search
    # Auto-select strategy based on target
    if target <= 500:
        # Profile scroll is usually enough; use monthly ranges just to fill small gaps
        interval_days = 30
        strategy = "monthly"
    elif target <= 1000:
        interval_days = 30
        strategy = "monthly"
    else:
        # Weekly ranges for denser coverage
        interval_days = 7
        strategy = "weekly"

    ranges = generate_date_ranges(interval_days)
    print(f"\nPhase 2: Searching {len(ranges)} {strategy} date ranges...")

    for i, (since, until) in enumerate(ranges):
        if len(all_tweets) >= target:
            print(f"\nReached target {target}!")
            break

        url = f"https://x.com/search?q=from%3A{handle}%20since%3A{since}%20until%3A{until}%20-filter%3Areplies&src=typed_query&f=live"
        prev = len(all_tweets)
        try:
            run_bu(["open", url])
            time.sleep(3)
            scroll_and_collect(all_tweets, handle)
        except Exception as e:
            print(f"  [{i+1}] Error: {e}")
            continue

        new = len(all_tweets) - prev
        if new > 0:
            print(f"  [{i+1}/{len(ranges)}] {since}->{until} +{new} -> total {len(all_tweets)}")
            save(all_tweets, args.output)

    save(all_tweets, args.output)
    print(f"\nDone! Total: {len(all_tweets)} tweets -> {args.output}")


if __name__ == '__main__':
    main()
