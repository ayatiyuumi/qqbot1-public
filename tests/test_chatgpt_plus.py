"""套餐授权和回复的离线测试。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import httpx
import nonebot
from nonebot.adapters.onebot.v11 import Adapter, GroupMessageEvent, PrivateMessageEvent

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init(_env_file=None)
    nonebot.get_driver().register_adapter(Adapter)

from scripts import chatgpt_plus_login as login
from src.bot_core import chatgpt_plus as plus
from src.plugins.ai_chat.plus_chat import _private_owner


class ChatGPTPlusTests(unittest.IsolatedAsyncioTestCase):
    def test_authorization_url_uses_pkce_and_reuses_issued_client(self):
        profile = {"host_id": "urn:uuid:test"}
        redirect = "http://127.0.0.1:1455/auth/callback"
        url = login.authorization_url(profile, redirect, "verifier", "fresh-state", "fresh-nonce")
        parsed = urlsplit(url)
        params = parse_qs(parsed.query)
        self.assertEqual(parsed.netloc, "auth.openai.com")
        self.assertEqual(params["client_id"], ["dynamic_agent_client"])
        self.assertEqual(params["redirect_uri"], [redirect])
        self.assertEqual(params["code_challenge_method"], ["S256"])
        self.assertIn(plus.PLAN_SCOPE, params["scope"][0].split())
        returning = login.authorization_url({**profile, "client_id": "oaiapp_fixture"}, redirect, "v", "s", "n")
        params = parse_qs(urlsplit(returning).query)
        self.assertEqual(params["client_id"], ["oaiapp_fixture"])
        self.assertNotIn("agent_name_hint", params)

    def test_named_chrome_profile_does_not_use_default_browser(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            profile = root / "Google" / "Chrome" / "User Data" / "Profile 2"
            profile.mkdir(parents=True)
            (profile / "Preferences").touch()
            chrome = root / "Google" / "Chrome" / "Application" / "chrome.exe"
            chrome.parent.mkdir(parents=True)
            chrome.touch()
            url = login.plus.ISSUER + "/example"
            with (
                patch.dict(login.os.environ, {"LOCALAPPDATA": folder, "ProgramFiles": folder}),
                patch.object(login.subprocess, "Popen") as start,
                patch.object(login.webbrowser, "open_new_tab") as default_browser,
            ):
                login.open_authorization_browser(url, "Profile 2")
                self.assertEqual(start.call_args.args[0], [chrome, "--profile-directory=Profile 2", "--new-window", url])
                default_browser.assert_not_called()

    def test_dpapi_encrypts_profile_and_binds_it_to_the_right_qq(self):
        profile = {"owner_qq": "10001", "refresh_token": "fixture-secret", "scope": plus.PLAN_SCOPE}
        with TemporaryDirectory() as folder, patch.object(plus, "profile_dir", return_value=Path(folder)):
            plus.save_profile(profile)
            self.assertNotIn(b"fixture-secret", (Path(folder) / "connection.dpapi").read_bytes())
            self.assertEqual(plus.read_profile(), profile)
            with self.assertRaises(plus.PlusError):
                plus.active_profile("10002")

    def test_only_owner_can_trigger_in_private(self):
        create_event = lambda event_type, user: event_type.model_construct(user_id=user)
        with patch.object(plus, "configured_owner", return_value="10001"):
            self.assertTrue(_private_owner(create_event(PrivateMessageEvent, 10001)))
            self.assertFalse(_private_owner(create_event(PrivateMessageEvent, 10002)))
            self.assertFalse(_private_owner(create_event(GroupMessageEvent, 10001)))

    def test_requires_actual_plan_scope(self):
        with self.assertRaises(plus.PlusError):
            plus.token_fields({"scope": "openid offline_access"})

    async def test_only_completed_response_returns_text(self):
        def stream(*events):
            text = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            return httpx.Response(200, text=text)

        delta = {"type": "response.output_text.delta", "delta": "答复"}
        self.assertEqual(await plus.read_text_response(stream(delta, {"type": "response.completed"})), "答复")
        with self.assertRaises(plus.PlusError):
            await plus.read_text_response(stream(delta))
        failed = {"type": "response.failed", "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}}
        with self.assertRaisesRegex(plus.PlusError, "额度已达上限"):
            await plus.read_text_response(stream(delta, failed))

    async def test_ask_uses_oauth_and_only_sends_this_question(self):
        profile = {"access_token": "fixture-oauth", "model": "fixture-model"}
        received = []

        def handle(request):
            received.append(request)
            return httpx.Response(200, content=(
                b'data: {"type":"response.output_text.delta","delta":"answer"}\n\n'
                b'data: {"type":"response.completed"}\n\n'
            ))

        async_client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with (
            patch.object(plus, "active_profile", return_value=profile) as active,
            patch.object(plus, "proxy_address", return_value=None),
            patch.object(plus.httpx, "AsyncClient", return_value=async_client),
        ):
            self.assertEqual(await plus.ask("10001", "my question"), "answer")
        active.assert_called_once_with("10001")
        self.assertEqual(len(received), 1)
        request = received[0]
        self.assertEqual(str(request.url), f"{plus.RESOURCE}/responses")
        self.assertEqual(request.headers["Authorization"], "Bearer fixture-oauth")
        self.assertEqual(json.loads(request.content), {
            "model": "fixture-model", "input": [{"role": "user", "content": "my question"}],
            "store": False, "stream": True,
        })

    async def test_image_question_only_sends_current_direct_images(self):
        received = []
        def handle(request):
            received.append(json.loads(request.content))
            return httpx.Response(200, content=(
                b'data: {"type":"response.output_text.delta","delta":"answer"}\n\n'
                b'data: {"type":"response.completed"}\n\n'
            ))
        client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
        with patch.object(plus, 'active_profile', return_value={'access_token': 'fixture', 'model': 'fixture-model'}), \
             patch.object(plus, 'proxy_address', return_value=None), \
             patch.object(plus.httpx, 'AsyncClient', return_value=client):
            await plus.ask('10001', '看这张图', images=[(b'current', 'image/png')])
        self.assertEqual(received[0]['input'], [{'role': 'user', 'content': [
            {'type': 'input_text', 'text': '看这张图'},
            {'type': 'input_image', 'image_url': 'data:image/png;base64,Y3VycmVudA=='},
        ]}])
        self.assertNotIn('tools', received[0])
        self.assertFalse(received[0]['store'])
