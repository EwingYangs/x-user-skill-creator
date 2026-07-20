#!/usr/bin/env python3

import importlib.util
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock


MODULE_PATH = pathlib.Path(__file__).with_name("scrape_tweets.py")
SPEC = importlib.util.spec_from_file_location("scrape_tweets", MODULE_PATH)
scrape_tweets = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(scrape_tweets)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class ScrapeTweetsTest(unittest.TestCase):
    def test_import_does_not_require_browser_use(self):
        self.assertIsNone(scrape_tweets._BROWSER_USE)

    def test_request_xquik_json_sends_api_key_headers(self):
        calls = []

        def fake_urlopen(request, timeout):
            calls.append((request, timeout))
            return FakeResponse({"tweets": []})

        with mock.patch.object(scrape_tweets.urllib.request, "urlopen", fake_urlopen):
            response = scrape_tweets.request_xquik_json(
                "https://example.test/",
                "test-key",
                "/api/v1/x/tweets/search",
                {"q": "from:naval", "limit": 10},
            )

        self.assertEqual(response, {"tweets": []})
        self.assertEqual(len(calls), 1)
        request, timeout = calls[0]
        self.assertEqual(timeout, 30)
        self.assertEqual(request.get_header("X-api-key"), "test-key")
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIn("q=from%3Anaval", request.full_url)
        self.assertIn("limit=10", request.full_url)

    def test_search_xquik_tweets_normalizes_nested_shapes(self):
        responses = [
            {
                "data": {
                    "tweets": [
                        {
                            "tweetId": "101",
                            "fullText": "Build useful tools.",
                            "createdAt": "2026-06-01T00:00:00Z",
                            "likeCount": 7,
                            "retweetCount": 2,
                            "viewCount": 50,
                        }
                    ],
                    "nextCursor": "next-page",
                }
            },
            {
                "items": [
                    {
                        "id": "102",
                        "text": "Keep defaults stable.",
                        "time": "2026-06-02T00:00:00Z",
                        "url": "https://x.com/naval/status/102",
                    }
                ]
            },
        ]

        def fake_request(base_url, api_key, path, params):
            self.assertEqual(base_url, "https://example.test")
            self.assertEqual(api_key, "test-key")
            self.assertEqual(path, scrape_tweets.XQUIK_SEARCH_PATH)
            return responses.pop(0)

        with mock.patch.object(scrape_tweets, "request_xquik_json", fake_request):
            tweets = scrape_tweets.search_xquik_tweets(
                "naval",
                5,
                "https://example.test",
                "test-key",
            )

        self.assertEqual(sorted(tweets), ["101", "102"])
        self.assertEqual(tweets["101"]["url"], "https://x.com/naval/status/101")
        self.assertEqual(tweets["101"]["likes"], 7)
        self.assertEqual(tweets["102"]["text"], "Keep defaults stable.")

    def test_normalize_xquik_tweet_supports_current_rest_shape(self):
        tweet = scrape_tweets.normalize_xquik_tweet(
            {
                "id": "103",
                "text": "Use the current response contract.",
                "created": 1_780_272_000,
                "like_count": 8,
                "retweet_count": 3,
                "view_count": 120,
            },
            "alice",
        )

        self.assertEqual(tweet["time"], "2026-06-01T00:00:00Z")
        self.assertEqual(tweet["likes"], 8)
        self.assertEqual(tweet["retweets"], 3)
        self.assertEqual(tweet["views"], 120)

    def test_xquik_cli_backend_writes_output_without_browser_use(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            output_path = os.path.join(tmp_dir, "tweets.json")

            with mock.patch.object(scrape_tweets, "search_xquik_tweets") as search:
                search.return_value = {
                    "1": {
                        "id": "1",
                        "text": "A useful tweet",
                        "time": "2026-06-01T00:00:00Z",
                        "url": "https://x.com/alice/status/1",
                        "likes": 0,
                        "retweets": 0,
                        "views": 0,
                    }
                }
                with mock.patch.dict(os.environ, {"XQUIK_API_KEY": "test-key"}):
                    with mock.patch.object(
                        scrape_tweets.sys,
                        "argv",
                        [
                            "scrape_tweets.py",
                            "--handle",
                            "alice",
                            "--output",
                            output_path,
                            "--backend",
                            "xquik",
                        ],
                    ):
                        scrape_tweets.main()

            with open(output_path, encoding="utf-8") as output_file:
                tweets = json.load(output_file)

        self.assertEqual(len(tweets), 1)
        self.assertEqual(tweets[0]["id"], "1")

    def test_save_accepts_output_filename_without_directory(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            current_directory = os.getcwd()
            try:
                os.chdir(tmp_dir)
                scrape_tweets.save(
                    {
                        "1": {
                            "id": "1",
                            "text": "Saved locally",
                            "time": "2026-06-01T00:00:00Z",
                        }
                    },
                    "tweets.json",
                )
                with open("tweets.json", encoding="utf-8") as output_file:
                    tweets = json.load(output_file)
            finally:
                os.chdir(current_directory)

        self.assertEqual(tweets[0]["id"], "1")


if __name__ == "__main__":
    unittest.main()
