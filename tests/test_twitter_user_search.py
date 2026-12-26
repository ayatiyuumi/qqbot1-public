"""搜索资料兼容性与错误处理；使用模拟响应，不读取真实 Cookie。"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import nonebot
from nonebot.adapters.onebot.v11 import Adapter

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
    nonebot.get_driver().register_adapter(Adapter)

from src.bot_core import x_login
from src.plugins.twitter_monitor import user_search


class TwitterUserSearchTests(unittest.IsolatedAsyncioTestCase):
    def test_modern_and_legacy_profile_counts(self) -> None:
        modern = {"__typename": "User", "core": {"name": "Su", "screen_name": "example"},
                  "relationship_counts": {"followers": 12345, "following": 42},
                  "tweet_counts": {"tweets": 99}, "profile_bio": {"description": "Bio"}}
        profile = user_search._profile(modern)
        self.assertEqual((profile["followers"], profile["following"], profile["posts"]), (12345, 42, 99))
        legacy = {"__typename": "User", "legacy": {"name": "Su", "screen_name": "legacy",
                  "followers_count": 100, "friends_count": 5, "statuses_count": 30}}
        self.assertEqual(user_search._profile(legacy)["followers"], 100)
        self.assertIsNone(user_search._profile({"core": {"screen_name": "unknown"}})["followers"])
        users = user_search._users({"entries": [modern, legacy, modern]})
        self.assertEqual(len(users), 2)

    async def test_http_200_auth_error_is_not_treated_as_no_matches(self) -> None:
        client = AsyncMock()
        response = Mock(status_code=200)
        response.json.return_value = {"errors": [{"code": 89, "message": "unsafe upstream text"}]}
        client.post.return_value = response
        metadata = {"graphql": {"SearchTimeline": {"queryId": "test_query_id", "features": {}}}}
        with self.assertRaisesRegex(user_search.UserSearchError, "登录态失效") as error:
            await user_search._query(client, metadata, "SearchTimeline", {}, {})
        self.assertNotIn("unsafe upstream text", str(error.exception))

    async def test_rate_limit_is_reported_without_raw_response(self) -> None:
        client = AsyncMock()
        client.post.return_value = Mock(status_code=429)
        metadata = {"graphql": {"SearchTimeline": {"queryId": "test_query_id"}}}
        with self.assertRaisesRegex(user_search.UserSearchError, "限流"):
            await user_search._query(client, metadata, "SearchTimeline", {}, {})

    async def test_exact_names_are_ranked_first_and_metadata_cannot_change_request_host(self) -> None:
        client = AsyncMock()
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"entries": [
            {"__typename": "User", "core": {"screen_name": "related", "name": "Su example"}, "relationship_counts": {"followers": 99999}},
            {"__typename": "User", "core": {"screen_name": "exact", "name": "Su"}, "relationship_counts": {"followers": 10}},
        ]}}
        client.post.return_value = response
        client.cookies = Mock(jar=[])
        client.__aenter__.return_value = client
        metadata = {"header": {"authorization": "Bearer public-test-token"}, "graphql": {
            "SearchTimeline": {"queryId": "test_query_id", "url": "https://untrusted.invalid/search"},
        }}
        with patch.object(user_search, "_auth_token", return_value="test-login-cookie"), patch.object(
            user_search, "_api_metadata", new=AsyncMock(return_value=metadata)
        ), patch.object(user_search.config, "_load_config", return_value={}), patch.object(
            user_search.config, "_proxy", return_value=""
        ), patch.object(user_search.httpx, "AsyncClient", return_value=client):
            users = await user_search.search_people("su")
        self.assertEqual(users[0]["screen_name"], "exact")
        self.assertEqual(client.post.await_args.args[0], "https://x.com/i/api/graphql/test_query_id/SearchTimeline")


class TwitterAuthTokenTests(unittest.TestCase):
    def test_reads_rsshub_env_without_exposing_other_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text('OTHER=secret\nTWITTER_AUTH_TOKEN="abc,def"\n', encoding="utf-8")
            with (
                patch.object(x_login, "_RSSHUB_ENV", env),
                patch.object(x_login, "cookie_value", return_value=""),
                patch.dict(os.environ, {"TWITTER_AUTH_TOKEN": ""}, clear=False),
            ):
                self.assertEqual(x_login.twitter_auth_token(), "abc")


if __name__ == "__main__":
    unittest.main()
