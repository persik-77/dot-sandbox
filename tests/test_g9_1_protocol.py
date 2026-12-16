"""Offline contracts for the Bridge catalogue and text JSON protocol."""

import json
import unittest

from bridge import _protocol as wire


class ProtocolCompatibility(unittest.TestCase):
    def decode(self, response, expected_status):
        status, headers, body = response
        self.assertEqual(status, expected_status)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Content-Length"], str(len(body)))
        return json.loads(body)

    def test_models_are_discoverable_without_chat_ids(self):
        self.assertEqual(wire.route("GET", "/v1/models", {}, b""), (None, None))
        catalogue = self.decode(wire.models(["second", "first"]), 200)
        self.assertEqual(catalogue["object"], "list")
        self.assertEqual([row["id"] for row in catalogue["data"]], ["first", "second"])
        for row in catalogue["data"]:
            self.assertEqual(row["object"], "model")
            self.assertIsInstance(row["created"], int)
            self.assertEqual(row["owned_by"], "local")

    def test_quoted_utf8_has_same_chat_semantics(self):
        body = '{"model":"first","messages":[{"role":"user","content":"Привет"}]}'.encode()
        for media in ("application/json", "application/json; charset=utf-8",
                      'application/json; charset="UTF-8"'):
            with self.subTest(media=media):
                headers = {"content-type": media, "x-session-id": "s1", "x-request-id": "r1"}
                sid, rid = wire.route("POST", "/v1/chat/completions", headers, body)
                self.assertEqual((sid, rid), ("s1", "r1"))
                model, transcript, stream = wire.parse(body)
                self.assertEqual((model, transcript, stream), ("first", (("user", "Привет"),), False))
                reply = self.decode(wire.completion(rid, model, "Добрый день", stream), 200)
                self.assertEqual((reply["object"], reply["id"], reply["model"]),
                                 ("chat.completion", "chatcmpl-r1", "first"))
                self.assertEqual(reply["choices"], [{"index": 0, "finish_reason": "stop",
                                  "message": {"role": "assistant", "content": "Добрый день"}}])

    def test_non_utf8_and_malformed_media_still_return_json_errors(self):
        for suffix in ('"utf-16"', '"utf-8', 'utf-8"', '"utf-8"; charset=utf-8'):
            with self.subTest(suffix=suffix), self.assertRaises(wire.Problem) as failure:
                wire.route("POST", "/v1/chat/completions",
                           {"content-type": "application/json; charset=" + suffix,
                            "x-session-id": "s1", "x-request-id": "r1"}, b"{}")
            error = self.decode(wire.error(failure.exception), 415)["error"]
            self.assertEqual((error["code"], error["type"]), ("media_type", "invalid_request_error"))
            self.assertTrue(error["message"])
            self.assertIsNone(error["param"])

    def test_wrong_methods_preserve_allow_header(self):
        for path, used, allowed in (("/v1/models", "POST", "GET"),
                                    ("/v1/chat/completions", "GET", "POST")):
            with self.assertRaises(wire.Problem) as failure:
                wire.route(used, path, {}, b"")
            response = wire.error(failure.exception)
            self.assertEqual(response[1]["Allow"], allowed)
            self.assertEqual(self.decode(response, 405)["error"]["code"], "method")
