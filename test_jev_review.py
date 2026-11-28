"""Offline tests for the opt-in local review feature."""

import io
import json
import unittest
from unittest.mock import Mock, patch

import jev_review
import jev_router


class ReviewStoreTests(unittest.TestCase):
    def setUp(self):
        self.clock = Mock(return_value=100.0)
        self.store = jev_review.ReviewStore(clock=self.clock)
        self.addCleanup(self.store.disable)

    def test_timer_removes_expired_text_without_a_read(self):
        timer = Mock()
        with patch.object(jev_review.threading, "Timer", return_value=timer) as factory:
            self.store.enable()
            self.store.capture([{"role": "user", "content": "expires"}])
            delay, callback = factory.call_args.args
            self.assertEqual(delay, jev_review.ITEM_TTL)
            timer.start.assert_called_once()
            self.clock.return_value += jev_review.ITEM_TTL
            callback(*factory.call_args.kwargs["args"])
            self.assertEqual(self.store._items, {})

    def test_disabled_by_default_and_captures_only_text_user_messages(self):
        messages = [
            {"role": "system", "content": "SECRET_SYSTEM"},
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "SECRET_ANSWER"},
            {"role": "tool", "content": "SECRET_TOOL"},
            {"role": "user", "content": [
                {"type": "text", "text": "second"},
                {"type": "image_url", "image_url": {"url": "SECRET_IMAGE"}},
            ]},
        ]
        self.store.capture(messages)
        self.assertEqual(self.store.items(), [])
        self.store.enable()
        self.store.capture(messages)
        item = self.store.items()[0]
        detail = self.store.get(item["id"])
        self.assertEqual(detail["messages"], ["first", "second"])
        self.assertNotIn("SECRET", json.dumps(detail))

    def test_retention_is_bounded_and_expiring_and_disable_clears(self):
        self.store.enable()
        for index in range(jev_review.MAX_ITEMS + 3):
            self.store.capture([{"role": "user", "content": str(index)}])
        self.assertEqual(len(self.store.items()), jev_review.MAX_ITEMS)
        self.assertEqual(self.store.get(self.store.items()[-1]["id"])["messages"], ["3"])
        self.clock.return_value += jev_review.ITEM_TTL
        self.assertEqual(self.store.items(), [])
        self.store.capture([{"role": "user", "content": "again"}])
        self.assertEqual(len(self.store.items()), 1)
        self.store.disable()
        self.assertEqual(self.store.state(), {"enabled": False, "count": 0})

    def test_known_secrets_are_redacted_in_string_and_multipart_messages(self):
        self.store.enable()
        self.store.capture([
            {"role": "user", "content": "key sk-test"},
            {"role": "user", "content": [{"type": "text", "text": "token access-token"}]},
        ], private_values=("sk-test", "access-token"))
        messages = self.store.get(self.store.items()[0]["id"])["messages"]
        self.assertEqual(messages, ["key [скрыто]", "token [скрыто]"])

    def test_caps_message_size(self):
        self.store.enable()
        self.store.capture([{"role": "user", "content": "x" * (jev_review.MAX_MESSAGE_CHARS + 5)}])
        detail = self.store.get(self.store.items()[0]["id"])
        self.assertEqual(len(detail["messages"][0]), jev_review.MAX_MESSAGE_CHARS)


class AnalyzerTests(unittest.TestCase):
    def test_builds_single_explicit_non_streaming_request(self):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": "Возможное улучшение"}}]
        }).encode()
        opener = Mock(return_value=response)
        result = jev_review.analyze_text("my prompt", "sk-test", opener=opener)
        self.assertEqual(result, "Возможное улучшение")
        request = opener.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], jev_review.REVIEW_MODEL)
        self.assertFalse(payload["stream"])
        self.assertIn("my prompt", payload["messages"][1]["content"])
        self.assertIn("недоверенные данные", payload["messages"][0]["content"])
        self.assertEqual(request.full_url, "https://polza.ai/api/v1/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer sk-test")
        response.read.assert_called_once_with(jev_review.MAX_RESPONSE_BYTES + 1)
        self.assertEqual(opener.call_args.kwargs["timeout"], jev_review.REVIEW_TIMEOUT)

    def test_redirect_is_refused_before_forwarding_authorization(self):
        request = jev_review.urllib.request.Request(
            "https://polza.ai/api/v1/chat/completions",
            data=b"{}", headers={"Authorization": "Bearer sk-test"},
        )
        result = jev_review._NoRedirect().redirect_request(
            request, None, 302, "Found", {}, "https://attacker.example/",
        )
        self.assertIsNone(result)

    def test_rejects_empty_or_overlong_text_before_network(self):
        opener = Mock()
        for text in ("", "x" * (jev_review.MAX_REVIEW_CHARS + 1)):
            with self.subTest(length=len(text)), self.assertRaises(ValueError):
                jev_review.analyze_text(text, "sk-test", opener=opener)
        opener.assert_not_called()


class Headers(dict):
    def get_all(self, name, default=None):
        return [self[name]] if name in self else (default or [])


class ReviewHandlerTests(unittest.TestCase):
    def setUp(self):
        jev_router.review_store.disable()
        self.addCleanup(jev_router.review_store.disable)
        self.token_patch = patch.object(jev_router, "review_token", "test-token")
        self.token_patch.start()
        self.addCleanup(self.token_patch.stop)
        key_patch = patch.object(jev_router, "KEY", "fake-review-key")
        key_patch.start()
        self.addCleanup(key_patch.stop)

    def handler(self, method, path, headers=None, body=b""):
        handler = jev_router.Handler.__new__(jev_router.Handler)
        handler.command = method
        handler.path = path
        handler.server = Mock(server_port=8787)
        handler.headers = Headers({"Host": "127.0.0.1:8787", **(headers or {})})
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.send_bytes = Mock()
        handler.end_headers = Mock()
        return handler

    def response(self, handler):
        if handler.send_bytes.called:
            code, _ctype, data = handler.send_bytes.call_args.args
            return code, data
        return handler.send_response.call_args.args[0], handler.wfile.getvalue()

    def test_api_requires_local_host_origin_and_token(self):
        for headers in (
            {"X-Jev-Review-Token": "test-token"},
            {"Host": "attacker.example", "Origin": "http://127.0.0.1:8787",
             "X-Jev-Review-Token": "test-token"},
            {"Origin": "http://attacker.example", "X-Jev-Review-Token": "test-token"},
            {"Origin": "null", "X-Jev-Review-Token": "test-token",
             "X-Jev-Review-Confirm": "yes"},
        ):
            handler = self.handler("POST", "/jev-review/api/enable", headers)
            handler.do_POST()
            self.assertEqual(self.response(handler)[0], 403)
        self.assertFalse(jev_router.review_store.state()["enabled"])

    def test_review_requires_separate_confirmation_header(self):
        handler = self.handler("POST", "/jev-review/api/enable", {
            "Origin": "http://127.0.0.1:8787", "X-Jev-Review-Token": "test-token",
        })
        handler.do_POST()
        self.assertEqual(self.response(handler)[0], 400)
        self.assertFalse(jev_router.review_store.state()["enabled"])

    def test_enable_and_disable_use_explicit_local_controls(self):
        headers = {"Origin": "http://127.0.0.1:8787", "X-Jev-Review-Token": "test-token",
                   "X-Jev-Review-Confirm": "yes"}
        handler = self.handler("POST", "/jev-review/api/enable", headers)
        handler.do_POST()
        self.assertEqual(self.response(handler)[0], 200)
        self.assertTrue(jev_router.review_store.state()["enabled"])
        handler = self.handler("POST", "/jev-review/api/disable", headers)
        handler.do_POST()
        self.assertFalse(jev_router.review_store.state()["enabled"])

    def test_review_invokes_billable_call_only_after_confirmed_selection(self):
        jev_router.review_store.enable()
        first = "x" * jev_review.MAX_MESSAGE_CHARS
        second = "y" * jev_review.MAX_MESSAGE_CHARS
        jev_router.review_store.capture([{"role": "user", "content": first},
                                         {"role": "user", "content": second}])
        item_id = jev_router.review_store.items()[0]["id"]
        headers = {"Origin": "http://127.0.0.1:8787", "X-Jev-Review-Token": "test-token",
                   "X-Jev-Review-Confirm": "yes"}
        with patch.object(jev_router, "analyze_text", return_value="suggestion") as analyze:
            handler = self.handler("POST", "/jev-review/api/analyze/" + item_id, headers)
            handler.do_POST()
        self.assertEqual(self.response(handler)[0], 200)
        sent = first + "\n\n" + second
        self.assertEqual(len(sent), jev_review.MAX_REVIEW_CHARS)
        analyze.assert_called_once_with(sent, jev_router.KEY)
        self.assertEqual(json.loads(self.response(handler)[1])["result"], "suggestion")

    def test_normal_chat_capture_obeys_opt_in_and_keeps_proxy_behavior(self):
        body = json.dumps({"model": "explicit/model", "messages": [
            {"role": "user", "content": "prompt"},
            {"role": "assistant", "content": "answer"},
        ]}).encode()
        headers = {"Content-Length": str(len(body))}
        with patch.object(jev_router, "open_upstream", return_value=(Mock(), None)):
            handler = self.handler("POST", "/v1/chat/completions", headers, body)
            handler.stream = Mock()
            handler.do_POST()
        self.assertEqual(jev_router.review_store.items(), [])
        jev_router.review_store.enable()
        with patch.object(jev_router, "open_upstream", return_value=(Mock(), None)):
            handler = self.handler("POST", "/v1/chat/completions", headers, body)
            handler.stream = Mock()
            handler.do_POST()
        detail = jev_router.review_store.get(jev_router.review_store.items()[0]["id"])
        self.assertEqual(detail["messages"], ["prompt"])


if __name__ == "__main__":
    unittest.main()
