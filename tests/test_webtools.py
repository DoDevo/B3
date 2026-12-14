"""Tests for b3_agent.webtools; all HTTP is mocked, nothing leaves the box."""

import io
import json
import socket
import time
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b3_agent import webtools

API_ENV = {"B3_BASE_URL": "https://api.example/v1/", "B3_API_KEY": "test-key",
           "B3_MODEL": "chat-model"}
PUBLIC_DNS = [(2, 1, 6, "", ("93.184.216.34", 0))]

# No real network: macOS DNS/socket hangs must fail fast, never block CI.
# Tests needing DNS/HTTP mock it explicitly (public_dns / recording_opener).
def _no_network(*args, **kwargs):
    raise OSError("real network disabled in test_webtools")

_PATCHERS = []
def setUpModule():
    webtools.DNS_TIMEOUT = 2
    for target in ("socket.getaddrinfo", "socket.create_connection", "urllib.request.urlopen"):
        patcher = mock.patch(target, _no_network)
        patcher.start()
        _PATCHERS.append(patcher)

def tearDownModule():
    while _PATCHERS:
        _PATCHERS.pop().stop()


class FakeHeaders(dict):
    def get_param(self, name):
        return None


class FakeResponse:
    def __init__(self, body, content_type="text/html; charset=utf-8", url=""):
        self._body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.headers = FakeHeaders({"Content-Type": content_type})
        self.status = 200
        self._url = url

    def read(self, amount=-1):
        return self._body if amount is None or amount < 0 else self._body[:amount]

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def recording_opener(responses, calls):
    queue = list(responses)

    def opener(request, timeout=None):
        calls.append((request, timeout))
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if not item._url:
            item._url = request.full_url
        return item

    return opener


def json_response(payload):
    return FakeResponse(json.dumps(payload), "application/json")


def public_dns():
    return mock.patch.object(webtools.socket, "getaddrinfo", return_value=PUBLIC_DNS)


class HtmlToTextTests(unittest.TestCase):
    def test_title_text_links_and_skipped_tags(self):
        title, text = webtools.html_to_text(
            "<html><head><title> My &amp; Page </title><style>p{}</style></head>"
            "<body><h1>Hello</h1><script>evil()</script>"
            "<p>See <a href='https://example.com/docs'>the docs</a>.</p>"
            "<ul><li>one</li><li>two</li></ul>"
            "<img alt='a cat'></body></html>")
        self.assertEqual(title, "My & Page")
        self.assertIn("Hello", text)
        self.assertIn("the docs (https://example.com/docs)", text)
        self.assertIn("- one", text)
        self.assertIn("[image: a cat]", text)
        self.assertNotIn("evil", text)

    def test_empty_input(self):
        self.assertEqual(webtools.html_to_text(""), ("", ""))


class WebFetchTests(unittest.TestCase):
    def test_fetch_html_page(self):
        calls = []
        opener = recording_opener(
            [FakeResponse("<title>T</title><p>Body text</p>")], calls)
        with public_dns():
            result = webtools.web_fetch("https://example.com/page", opener=opener)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["title"], "T")
        self.assertIn("Body text", result["text"])
        self.assertFalse(result["truncated"])
        self.assertEqual(calls[0][0].get_header("User-agent"), webtools.USER_AGENT)

    def test_private_and_local_urls_are_refused_without_a_request(self):
        calls = []
        opener = recording_opener([], calls)
        for url in ("http://127.0.0.1/admin", "http://localhost:8080/",
                    "http://192.168.1.1/", "file:///etc/passwd",
                    "https://user:pass@example.com/"):
            result = webtools.web_fetch(url, opener=opener)
            self.assertFalse(result["ok"], url)
        self.assertEqual(calls, [])

    def test_hostname_resolving_to_private_address_is_refused(self):
        private = [(2, 1, 6, "", ("10.0.0.5", 0))]
        with mock.patch.object(webtools.socket, "getaddrinfo", return_value=private):
            result = webtools.web_fetch("https://sneaky.example/", opener=recording_opener([], []))
        self.assertFalse(result["ok"])
        self.assertIn("private", result["error"])

    def test_text_is_capped_and_marked_truncated(self):
        opener = recording_opener([FakeResponse("x" * 500, "text/plain")], [])
        with public_dns():
            result = webtools.web_fetch("https://example.com/big", max_chars=200,
                                        opener=opener)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["truncated"])
        self.assertIn("[truncated]", result["text"])
        self.assertLess(len(result["text"]), 260)

    def test_binary_content_is_rejected(self):
        opener = recording_opener([FakeResponse(b"%PDF-1.4", "application/pdf")], [])
        with public_dns():
            result = webtools.web_fetch("https://example.com/a.pdf", opener=opener)
        self.assertFalse(result["ok"])
        self.assertIn("application/pdf", result["error"])

    def test_http_error_becomes_error_dict(self):
        error = urllib.error.HTTPError("https://example.com/", 429, "Too Many",
                                       None, io.BytesIO(b"slow down"))
        opener = recording_opener([error], [])
        with public_dns():
            result = webtools.web_fetch("https://example.com/", opener=opener)
        self.assertFalse(result["ok"])
        self.assertEqual(result["status"], 429)
        self.assertIn("slow down", result["error"])


class WebSearchTests(unittest.TestCase):
    def test_unconfigured_search_is_gracefully_unavailable(self):
        result = webtools.web_search("b3 agent", env={})
        self.assertFalse(result["ok"])
        self.assertTrue(result["unavailable"])
        self.assertIn("B3_SEARCH_ENDPOINT", result["error"])

    def test_post_search_normalises_and_dedupes_rows(self):
        calls = []
        payload = {"data": {"web": [
            {"title": "One", "url": "https://a.example/", "description": "first"},
            {"name": "Copy", "link": "https://a.example/", "snippet": "dupe"},
            {"title": "Two", "href": "https://b.example/", "content": "second"},
            {"title": "No link"},
        ]}}
        opener = recording_opener([json_response(payload)], calls)
        env = {"B3_SEARCH_ENDPOINT": "https://search.example/api",
               "B3_SEARCH_API_KEY": "search-key"}
        result = webtools.web_search("hello world", limit=5, opener=opener, env=env)
        self.assertTrue(result["ok"], result)
        self.assertEqual([row["url"] for row in result["results"]],
                         ["https://a.example/", "https://b.example/"])
        self.assertEqual(result["results"][0]["position"], 1)
        request = calls[0][0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data)["query"], "hello world")
        self.assertEqual(request.get_header("Authorization"), "Bearer search-key")

    def test_placeholder_endpoint_uses_get(self):
        calls = []
        opener = recording_opener(
            [json_response([{"title": "Hit", "url": "https://c.example/"}])], calls)
        env = {"B3_SEARCH_ENDPOINT": "https://search.example/find?q={query}&n={limit}"}
        result = webtools.web_search("two words", limit=3, opener=opener, env=env)
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls[0][0].full_url,
                         "https://search.example/find?q=two+words&n=3")
        self.assertEqual(calls[0][0].get_method(), "GET")

    def test_non_json_reply_is_an_error_dict(self):
        opener = recording_opener([FakeResponse("not json", "text/plain")], [])
        result = webtools.web_search(
            "x", endpoint="https://search.example/api", opener=opener, env={})
        self.assertFalse(result["ok"])
        self.assertIn("JSON", result["error"])


class MediaHelperTests(unittest.TestCase):
    def test_vision_unavailable_without_api_settings(self):
        result = webtools.vision_describe("https://example.com/cat.png",
                                          env={"B3_MODEL": "m"})
        self.assertFalse(result["ok"])
        self.assertTrue(result["unavailable"])

    def test_vision_describes_remote_image(self):
        calls = []
        reply = {"choices": [{"message": {"content": "A cat on a mat."}}]}
        opener = recording_opener([json_response(reply)], calls)
        result = webtools.vision_describe("https://example.com/cat.png",
                                          prompt="What is this?", opener=opener,
                                          env=API_ENV)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["description"], "A cat on a mat.")
        request = calls[0][0]
        self.assertEqual(request.full_url, "https://api.example/v1/chat/completions")
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "chat-model")
        content = payload["messages"][0]["content"]
        self.assertEqual(content[1]["image_url"]["url"], "https://example.com/cat.png")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-key")

    def test_vision_encodes_local_image_as_data_url(self):
        calls = []
        reply = {"choices": [{"message": {"content": [{"text": "pixels"}]}}]}
        opener = recording_opener([json_response(reply)], calls)
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "dot.png"
            image.write_bytes(b"\x89PNG fake")
            result = webtools.vision_describe(str(image), opener=opener, env=API_ENV)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["description"], "pixels")
        payload = json.loads(calls[0][0].data)
        url = payload["messages"][0]["content"][1]["image_url"]["url"]
        self.assertTrue(url.startswith("data:image/png;base64,"), url)

    def test_image_generate_returns_url_without_b64_by_default(self):
        calls = []
        reply = {"data": [{"url": "https://img.example/1.png",
                           "revised_prompt": "a tidy prompt",
                           "b64_json": "AAAA"}]}
        opener = recording_opener([json_response(reply)], calls)
        result = webtools.image_generate("draw a boat", opener=opener, env=API_ENV)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["images"][0]["url"], "https://img.example/1.png")
        self.assertTrue(result["images"][0]["has_b64"])
        self.assertNotIn("b64_json", result["images"][0])
        self.assertEqual(calls[0][0].full_url,
                         "https://api.example/v1/images/generations")

    def test_text_to_speech_writes_file(self):
        calls = []
        opener = recording_opener([FakeResponse(b"ID3-fake-audio", "audio/mpeg")], calls)
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "nested" / "hello.mp3"
            result = webtools.text_to_speech("Hello B3", output_path=str(target),
                                             opener=opener, env=API_ENV)
            self.assertTrue(result["ok"], result)
            self.assertEqual(target.read_bytes(), b"ID3-fake-audio")
        payload = json.loads(calls[0][0].data)
        self.assertEqual(payload["model"], "tts-1")
        self.assertEqual(payload["input"], "Hello B3")
        self.assertEqual(calls[0][0].full_url, "https://api.example/v1/audio/speech")

    def test_text_to_speech_rejects_overlong_text(self):
        result = webtools.text_to_speech("x" * 4001, opener=recording_opener([], []),
                                         env=API_ENV)
        self.assertFalse(result["ok"])
        self.assertIn("4000", result["error"])

    def test_transcribe_audio_sends_multipart(self):
        calls = []
        opener = recording_opener([json_response({"text": "hello there"})], calls)
        result = webtools.transcribe_audio(b"RIFF-fake", filename="note.wav",
                                           language="en", opener=opener, env=API_ENV)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "hello there")
        request = calls[0][0]
        self.assertEqual(request.full_url,
                         "https://api.example/v1/audio/transcriptions")
        self.assertIn(b'filename="note.wav"', request.data)
        self.assertIn(b"whisper-1", request.data)
        self.assertIn(b"RIFF-fake", request.data)
        self.assertTrue(request.get_header("Content-type")
                        .startswith("multipart/form-data; boundary="))

    def test_missing_files_are_error_dicts(self):
        self.assertFalse(webtools.vision_describe("/no/such.png", env=API_ENV)["ok"])
        self.assertFalse(webtools.transcribe_audio("/no/such.wav", env=API_ENV)["ok"])


class ToolsetTests(unittest.TestCase):
    def test_availability_reflects_configuration(self):
        empty = webtools.availability(env={})
        self.assertTrue(empty["web_fetch"])
        self.assertFalse(empty["web_search"])
        self.assertFalse(empty["vision_describe"])
        full = webtools.availability(env=dict(
            API_ENV, B3_SEARCH_ENDPOINT="https://search.example/api"))
        self.assertTrue(all(full.values()), full)

    def test_openai_tools_hide_unconfigured_tools(self):
        names = [spec["function"]["name"] for spec in webtools.openai_tools(env={})]
        self.assertEqual(names, ["web_fetch", "web_extract"])
        everything = webtools.openai_tools(env={}, include_unavailable=True)
        self.assertEqual(len(everything), 9)
        self.assertEqual(set(webtools.TOOLSETS), {"web", "vision", "voice"})

    def test_call_tool_dispatch_and_unknown_name(self):
        result = webtools.call_tool("web_search", {"query": "x"}, env={})
        self.assertTrue(result["unavailable"])
        result = webtools.call_tool("nope", {}, env={})
        self.assertFalse(result["ok"])
        self.assertIn("Unknown", result["error"])


class DnsTimeoutTests(unittest.TestCase):
    def test_slow_dns_times_out_instead_of_hanging(self):
        def slow_dns(host, *args, **kwargs):
            time.sleep(0.5)
            return PUBLIC_DNS
        started = time.monotonic()
        with mock.patch.object(webtools.socket, "getaddrinfo", slow_dns), mock.patch.object(webtools, "DNS_TIMEOUT", 0.05):
            self.assertIsNotNone(webtools.validate_url("https://example.com/"))
        self.assertLess(time.monotonic() - started, 0.4)

    def test_reserved_hosts_never_resolve(self):
        with mock.patch.object(webtools.socket, "getaddrinfo", side_effect=AssertionError("DNS called")):
            self.assertIsNotNone(webtools.validate_url("https://api.example/x"))
            self.assertIsNotNone(webtools.validate_url("https://host.invalid/x"))

    def test_unmocked_network_is_disabled(self):
        with self.assertRaises(OSError):
            socket.getaddrinfo("example.com", None)


if __name__ == "__main__":
    pass
class ExtraToolTests(unittest.TestCase):
    def test_extract_links_resolves_and_dedupes(self):
        links = webtools.extract_links(
            "<a href='/a'>a</a><a href='https://x.example/b#frag'>b</a>"
            "<a href='/a'>again</a><a href='mailto:a@b.c'>mail</a>",
            base_url="https://site.example/dir/page")
        self.assertEqual(links, ["https://site.example/a", "https://x.example/b"])

    def test_web_extract_batches_and_caps_at_five(self):
        calls = []
        opener = recording_opener(
            [FakeResponse("<p>page %d</p>" % i) for i in range(5)], calls)
        urls = ["https://example.com/%d" % i for i in range(7)]
        with public_dns():
            result = webtools.web_extract(urls, opener=opener)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["count"], 5)
        self.assertEqual(result["succeeded"], 5)
        self.assertEqual(len(calls), 5)

    def test_image_edit_sends_multipart(self):
        calls = []
        reply = {"data": [{"url": "https://img.example/edited.png"}]}
        opener = recording_opener([json_response(reply)], calls)
        result = webtools.image_edit(b"\x89PNG fake", "make it blue",
                                     opener=opener, env=API_ENV)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["images"][0]["url"],
                         "https://img.example/edited.png")
        request = calls[0][0]
        self.assertEqual(request.full_url, "https://api.example/v1/images/edits")
        self.assertIn(b"make it blue", request.data)
        self.assertIn(b'filename="image.png"', request.data)

    def test_video_describe_uses_video_url_content(self):
        calls = []
        reply = {"choices": [{"message": {"content": "A train passes."}}]}
        opener = recording_opener([json_response(reply)], calls)
        result = webtools.video_describe("https://example.com/clip.mp4",
                                         opener=opener, env=API_ENV)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["description"], "A train passes.")
        payload = json.loads(calls[0][0].data)
        content = payload["messages"][0]["content"]
        self.assertEqual(content[1]["type"], "video_url")
        self.assertEqual(content[1]["video_url"]["url"],
                         "https://example.com/clip.mp4")

    def test_extra_tools_registered(self):
        ready = webtools.availability(env={})
        self.assertTrue(ready["web_extract"])
        self.assertFalse(ready["image_edit"])
        self.assertIn("web_extract", webtools.TOOLSETS["web"])
        self.assertIn("video_describe", webtools.TOOLSETS["vision"])
        result = webtools.call_tool("image_edit",
                                    {"image": "/no.png", "prompt": "x"}, env={})
        self.assertFalse(result["ok"])




if __name__ == "__main__":
    unittest.main()
