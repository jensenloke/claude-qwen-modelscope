"""Disposable fixtures only; this suite never contacts ModelScope or loads a real key."""
import contextlib
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from adapter import AdapterServer, Config, encode, limit_images, normalize_tool_changes, separate_tool_results
from protocol import ProtocolError, StreamRepair, normalize_message, sse_events


def event(kind, **data):
    return {"type": kind, **data}


def start(index, kind="text", **data):
    return event("content_block_start", index=index, content_block={"type": kind, **data})


def delta(index, kind, **data):
    return event("content_block_delta", index=index, delta={"type": kind, **data})


MESSAGE_START = event("message_start", message={"id": "msg_test", "type": "message", "role": "assistant",
                                               "model": "test", "content": [], "usage": {"input_tokens": 1, "output_tokens": 0}})
END = [event("message_delta", delta={"stop_reason": "end_turn"}, usage={"output_tokens": 3}), event("message_stop")]
BROKEN = [MESSAGE_START, start(0, text=""), delta(0, "thinking_delta", thinking="private fixture reasoning"),
          delta(0, "text_delta", text="OK"), event("content_block_stop", index=0), *END]
THINKING_ONLY = [MESSAGE_START, start(0, "thinking", thinking="", signature=""),
                 delta(0, "thinking_delta", thinking="fixture reasoning"), event("content_block_stop", index=0), *END]
TRUNCATED_TOOL = [MESSAGE_START, start(0, "tool_use", id="t", name="Write", input={}),
                  delta(0, "input_json_delta", partial_json='{"file_path":"a.txt","content":"long'),
                  event("content_block_stop", index=0),
                  event("message_delta", delta={"stop_reason": "max_tokens"}, usage={"output_tokens": 16384}),
                  event("message_stop")]
STREAM_MODES = ("stream", "truncated", "stream_error", "empty", "empty_then_stream",
                "thinking_only", "thinking_only_then_stream", "truncated_then_stream", "truncated_tool")


def repair(events):
    normalizer, result = StreamRepair(), []
    for value in events:
        result.extend(normalizer.feed(value))
    normalizer.finish()
    return result


def assembled(events):
    blocks, active = {}, set()
    for value in events:
        kind, index = value.get("type"), value.get("index")
        if kind == "content_block_start":
            assert not active, "Output blocks must be serialized"
            assert index not in blocks
            blocks[index] = dict(value["content_block"])
            active.add(index)
        elif kind == "content_block_delta":
            assert index in active
            change = value["delta"]
            expected = {"text_delta": "text", "thinking_delta": "thinking", "signature_delta": "thinking",
                        "input_json_delta": "tool_use"}.get(change["type"])
            if expected:
                assert blocks[index]["type"] == expected
            for key in ("text", "thinking", "signature", "partial_json"):
                if key in change:
                    blocks[index][key] = blocks[index].get(key, "") + change[key]
        elif kind == "content_block_stop":
            assert index in active
            active.remove(index)
    assert not active
    return list(blocks.values())


class ProtocolTests(unittest.TestCase):
    def test_mislabeled_thinking_and_text(self):
        blocks = assembled(repair(BROKEN))
        self.assertEqual([b["type"] for b in blocks], ["thinking", "text"])
        self.assertEqual(blocks[0]["thinking"], "private fixture reasoning")
        self.assertEqual(blocks[0]["signature"], "")
        self.assertEqual(blocks[1]["text"], "OK")

    def test_valid_stream_signatures_and_unknown_events_survive(self):
        values = [MESSAGE_START, start(0, "thinking", thinking="", signature=""),
                  delta(0, "thinking_delta", thinking="fixture"), delta(0, "signature_delta", signature="opaque-provider-signature"),
                  event("content_block_stop", index=0), start(1, text=""), delta(1, "text_delta", text="OK"),
                  event("content_block_stop", index=1), event("future_notice", data={"opaque": True}), *END]
        self.assertEqual(repair(values), values)

    def test_parallel_tools_keep_ids_and_exact_fragment_order(self):
        values = [MESSAGE_START, start(0, "tool_use", id="tool_a", name="Read", input={}),
                  start(1, "tool_use", id="tool_b", name="Read", input={}),
                  delta(0, "input_json_delta", partial_json='{"file_path":"a'),
                  delta(1, "input_json_delta", partial_json='{"file_path":"b'),
                  delta(0, "input_json_delta", partial_json='.txt"}'), event("content_block_stop", index=0),
                  delta(1, "input_json_delta", partial_json='.txt"}'), event("content_block_stop", index=1), *END]
        blocks = assembled(repair(values))
        self.assertEqual([b["id"] for b in blocks], ["tool_a", "tool_b"])
        self.assertEqual([json.loads(b["partial_json"]) for b in blocks],
                         [{"file_path": "a.txt"}, {"file_path": "b.txt"}])

    def test_duplicate_message_start_and_empty_text_are_removed(self):
        values = [MESSAGE_START, MESSAGE_START, start(0, text=""), event("content_block_stop", index=0),
                  start(1, text=""), delta(1, "text_delta", text="OK"), event("content_block_stop", index=1), *END]
        result = repair(values)
        self.assertEqual(sum(e["type"] == "message_start" for e in result), 1)
        self.assertEqual(assembled(result), [{"type": "text", "text": "OK"}])

    def test_missing_stops_and_invalid_indices_fail(self):
        for values in [BROKEN[:-1], BROKEN[:3] + END,
                       [MESSAGE_START, delta({}, "text_delta", text="bad")],
                       [MESSAGE_START, start(0, text=""), start(0, text="")]]:
            with self.subTest(values=values), self.assertRaises(ProtocolError):
                repair(values)

    def test_parallel_buffer_is_bounded(self):
        normalizer = StreamRepair(max_pending=80)
        for value in [MESSAGE_START, start(0, text=""), start(1, text="")]:
            normalizer.feed(value)
        with self.assertRaises(ProtocolError):
            normalizer.feed(delta(1, "text_delta", text="x" * 100))

    def test_sse_multiline_comments_and_truncation(self):
        data = b': heartbeat\r\nevent: ping\r\ndata: {"type":\r\ndata: "ping"}\r\n\r\n'
        self.assertEqual(list(sse_events(io.BytesIO(data), time.monotonic() + 1)), [{"type": "ping"}])
        for raw in [b'data: {"type":"ping"}\n', b'data: bad\n\n', b'data: \xff\n\n']:
            with self.subTest(raw=raw), self.assertRaises(ProtocolError):
                list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
        with self.assertRaises(ProtocolError):
            list(sse_events(io.BytesIO(b"x" * 30), time.monotonic() + 1, max_line=20))
        with self.assertRaises(TimeoutError):
            list(sse_events(io.BytesIO(data), time.monotonic() - 1))

    def test_nonstream_thinking_reorder_preserves_tool_boundaries(self):
        tool = {"type": "tool_use", "id": "t", "name": "Read", "input": {"file_path": "x"}}
        message = {"type": "message", "content": [{"type": "text", "text": "prelude"},
                   {"type": "thinking", "thinking": "first", "signature": "s1"}, tool,
                   {"type": "text", "text": "answer"}, {"type": "thinking", "thinking": "second", "signature": "s2"}]}
        result = normalize_message(message)
        self.assertEqual([b["type"] for b in result["content"]], ["thinking", "text", "tool_use", "thinking", "text"])
        self.assertIs(result["content"][2], tool)

    def test_truncated_tool_detection_only_fires_on_incomplete_trailing_tool(self):
        max_end = [event("message_delta", delta={"stop_reason": "max_tokens"}, usage={"output_tokens": 16384}),
                   event("message_stop")]
        # Incomplete trailing tool JSON -> explicit error, no message_stop.
        result = repair(TRUNCATED_TOOL[:-2] + max_end)
        self.assertEqual(result[-1]["type"], "error")
        self.assertIn("truncated a tool call", result[-1]["error"]["message"])
        # Complete trailing tool JSON at max_tokens -> unchanged events.
        complete = [MESSAGE_START, start(0, "tool_use", id="t", name="Read", input={}),
                    delta(0, "input_json_delta", partial_json='{"file_path":"a.txt"}'),
                    event("content_block_stop", index=0), *max_end]
        self.assertEqual(repair(complete), complete)
        # Trailing text at max_tokens is ordinary truncation, not a tool error.
        text_last = [MESSAGE_START, start(0, "tool_use", id="t", name="Read", input={}),
                     delta(0, "input_json_delta", partial_json='{"file_path":"a.txt"}'),
                     event("content_block_stop", index=0), start(1, text=""),
                     delta(1, "text_delta", text="partial answer"), event("content_block_stop", index=1), *max_end]
        self.assertEqual(repair(text_last), text_last)


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.do_POST()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.requests.append((self.path, dict(self.headers), json.loads(raw) if raw else None))
        mode = self.server.mode
        if mode.endswith("_then_stream"):
            mode = mode[:-len("_then_stream")] if len(self.server.requests) == 1 else "stream"
        elif mode == "thinking_only_then_json":
            mode = "thinking_only_json" if len(self.server.requests) == 1 else "json"
        if mode == "timeout":
            time.sleep(0.2)
        status = 429 if mode in ("rate_limit", "error_drip") else 302 if mode == "redirect" else 200
        self.send_response(status)
        self.send_header("Content-Type", "text/event-stream" if mode in STREAM_MODES else "application/json")
        if mode == "rate_limit":
            self.send_header("Retry-After", "3")
        if mode == "redirect":
            self.send_header("Location", "http://untrusted.invalid/steal")
        self.end_headers()
        if mode in ("json_drip", "error_drip"):
            try:
                for _ in range(50):
                    self.wfile.write(b" ")
                    self.wfile.flush()
                    time.sleep(0.01)
            except OSError:
                pass
            return
        if mode == "empty":
            values = [MESSAGE_START, *END]
        elif mode == "thinking_only":
            values = THINKING_ONLY
        elif mode == "truncated_tool":
            values = TRUNCATED_TOOL
        elif mode in ("stream", "truncated", "stream_error"):
            values = BROKEN if mode == "stream" else BROKEN[:-1] if mode == "truncated" else [MESSAGE_START, event("error", error={"type": "overloaded_error", "message": "upstream-secret local-token"})]
        else:
            values = None
        if values is not None:
            body = b"".join(b"event: " + e["type"].encode() + b"\ndata: " + encode(e) + b"\n\n" for e in values)
        elif mode == "rate_limit":
            body = encode({"type": "error", "error": {"type": "rate_limit_error", "message": "upstream-secret local-token"}})
        elif self.path.startswith("/v1/models"):
            body = encode({"data": [{"id": "test"}]})
        elif self.path.startswith("/v1/messages/count_tokens"):
            body = encode({"input_tokens": 10})
        elif mode == "empty_json":
            body = encode({"type": "message", "content": []})
        elif mode == "thinking_only_json":
            body = encode({"type": "message", "content": [{"type": "thinking", "thinking": "fixture", "signature": "opaque"}]})
        else:
            body = encode({"type": "message", "content": [{"type": "text", "text": "OK"}, {"type": "thinking", "thinking": "fixture", "signature": "opaque"}]})
        try:
            self.wfile.write(body)
        except OSError:
            pass


@contextlib.contextmanager
def servers(mode="stream", **overrides):
    fixture = ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
    fixture.daemon_threads, fixture.mode, fixture.requests = True, mode, []
    config = Config("upstream-secret", "local-token", upstream_url=f"http://127.0.0.1:{fixture.server_port}", **overrides)
    adapter = AdapterServer(config)
    threads = [threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True) for s in (fixture, adapter)]
    for thread in threads:
        thread.start()
    try:
        yield adapter, fixture
    finally:
        adapter.stop()
        fixture.shutdown()
        fixture.server_close()
        for thread in threads:
            thread.join(timeout=1)


def request(adapter, payload=None, route="/v1/messages", headers=None, raw=None, method=None):
    base_headers = {"Authorization": "Bearer local-token", "Content-Type": "application/json"}
    base_headers.update(headers or {})
    if payload is None:
        payload = {"model": "test", "max_tokens": 8192, "stream": True, "messages": []}
    data = raw if raw is not None else encode(payload)
    req = urllib.request.Request(f"http://127.0.0.1:{adapter.server_port}" + route,
                                 data=None if method == "GET" else data, headers=base_headers, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=2)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        return response.status, dict(response.headers), response.read()


class InlineToolTests(unittest.TestCase):
    def test_user_instructions_after_tool_results_reach_separate_messages(self):
        result = {"type": "tool_result", "tool_use_id": "fixture", "content": "Exact output", "is_error": True}
        instruction = {"type": "text", "text": "Summarize instead of retrying."}
        image = {"type": "image", "source": {"type": "base64", "data": "fixture"}}
        payload = {"model": "test", "max_tokens": 128, "messages": [
            {"role": "user", "content": [result, instruction, image, result, instruction]}]}
        original = encode(payload)
        with servers(mode="json") as (adapter, fixture):
            self.assertEqual(request(adapter, payload)[0], 200)
            sent = fixture.requests[0][2]
        self.assertEqual([m["content"] for m in sent["messages"]],
                         [[result], [instruction, image], [result], [instruction]])
        self.assertEqual(encode(payload), original)

    def test_standalone_tool_results_and_plain_messages_are_unchanged(self):
        for content in ([{"type": "tool_result", "tool_use_id": "fixture", "content": "output"}], "Hello"):
            payload = {"messages": [{"role": "user", "content": content}]}
            self.assertIs(separate_tool_results(payload), payload)

    def tool(self, name):
        return {"name": name, "description": "fixture", "input_schema": {"type": "object"}, "defer_loading": True}

    def change(self, kind, name):
        return {"type": kind, "tool": {"type": "tool_reference", "name": name}}

    def test_reported_system_notice_preserves_text_and_activates_tools(self):
        notice = "Tools available. A file changed on disk; preserve it."
        payload = {"model": "test", "max_tokens": 8192, "tools": [self.tool("Artifact"), self.tool("SendFeedback")],
                   "messages": [{"role": "user", "content": "earlier"}] * 699 + [
                       {"role": "system", "content": [{"type": "text", "text": notice},
                        self.change("tool_addition", "Artifact"), self.change("tool_addition", "SendFeedback")]},
                       {"role": "user", "content": "Continue with the task"}]}
        original = encode(payload)
        with servers(mode="json") as (adapter, fixture):
            self.assertEqual(request(adapter, payload)[0], 200)
            sent = fixture.requests[0][2]
        self.assertIn(notice, sent["messages"][699]["content"])
        self.assertIsInstance(sent["messages"][699]["content"], str)
        self.assertEqual(sent["messages"][700], payload["messages"][700])
        self.assertTrue(all("defer_loading" not in t for t in sent["tools"]))
        self.assertEqual(encode(payload), original)

    def test_inline_definition_removal_and_readdition(self):
        definition = self.tool("NewTool")
        payload = {"tools": [self.tool("OldTool")], "messages": [
            {"role": "system", "content": [
                {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": definition}},
                self.change("tool_removal", "OldTool")]},
            {"role": "system", "content": [self.change("tool_removal", "NewTool"), self.change("tool_addition", "NewTool")]}]}
        sent = normalize_tool_changes(payload)
        self.assertEqual([t["name"] for t in sent["tools"]], ["NewTool"])
        self.assertEqual(sent["tools"][0]["input_schema"], definition["input_schema"])
        self.assertNotIn("defer_loading", sent["tools"][0])

    def test_compaction_does_not_reenable_historical_tools(self):
        payload = {"model": "test", "max_tokens": 8192, "tools": [], "messages": [
            {"role": "system", "content": [
                {"type": "tool_addition", "tool": {"type": "tool_definition", "definition": self.tool("Bash")}},
                self.change("tool_addition", "HistoricalRead")]},
            {"role": "user", "content": "Summarize the conversation. Do not call tools."}]}
        original = encode(payload)
        with servers(mode="json") as (adapter, fixture):
            self.assertEqual(request(adapter, payload)[0], 200)
            sent = fixture.requests[0][2]
        self.assertEqual(sent["tools"], [])
        self.assertIn("Tool available: Bash", sent["messages"][0]["content"])
        self.assertEqual(sent["messages"][1], payload["messages"][1])
        self.assertEqual(encode(payload), original)

    def test_ordinary_tool_history_and_images_are_untouched(self):
        history = [{"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": "Read", "input": {}}]},
                   {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": "exact result"},
                     {"type": "image", "source": {"type": "base64", "data": "fixture"}}]}]
        payload = {"messages": history}
        self.assertIs(normalize_tool_changes(payload), payload)

    def test_count_tokens_uses_same_normalization(self):
        payload = {"model": "test", "tools": [self.tool("Read")], "messages": [
            {"role": "system", "content": [self.change("tool_addition", "Read")]}]}
        with servers(mode="json") as (adapter, fixture):
            self.assertEqual(request(adapter, payload, route="/v1/messages/count_tokens")[0], 200)
            self.assertIsInstance(fixture.requests[0][2]["messages"][0]["content"], str)

    def test_missing_definition_is_explicit_and_does_not_reach_upstream(self):
        payload = {"model": "test", "max_tokens": 8192, "messages": [
            {"role": "system", "content": [self.change("tool_addition", "Missing")]}]}
        with servers() as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 400)
            self.assertIn(b"no definition", raw)
            self.assertEqual(fixture.requests, [])

    def test_unsupported_and_malformed_inline_tools_fail_locally(self):
        for descriptor in ("invalid", {"type": "tool_definition", "definition": None},
                           {"type": "mcp_toolset_reference", "server_name": "fixture"}):
            with self.subTest(descriptor=descriptor), servers(mode="json") as (adapter, fixture):
                payload = {"model": "test", "max_tokens": 8192, "messages": [
                    {"role": "system", "content": [{"type": "tool_addition", "tool": descriptor}]}]}
                self.assertEqual(request(adapter, payload)[0], 400)
                self.assertEqual(fixture.requests, [])

    def test_latest_inline_schema_replaces_original_and_other_tools_stay_unchanged(self):
        original = self.tool("Changed")
        updated = {**original, "input_schema": {"type": "object", "required": ["new_arg"]}}
        untouched = self.tool("Untouched")
        payload = {"tools": [original, untouched], "messages": [
            {"role": "system", "content": [{"type": "tool_addition", "tool": {
                "type": "tool_definition", "definition": updated}}]}]}
        sent = normalize_tool_changes(payload)
        self.assertEqual(sent["tools"][0]["input_schema"], updated["input_schema"])
        self.assertEqual(sent["tools"][1], untouched)
        self.assertEqual(payload["tools"][0], original)

    def test_unknown_content_and_non_system_messages_are_not_discarded(self):
        unknown = {"type": "future_block", "value": "preserve"}
        user = {"role": "user", "content": [self.change("tool_addition", "Read")]}
        payload = {"tools": [self.tool("Read")], "messages": [user,
            {"role": "system", "content": [unknown, self.change("tool_addition", "Read")]}]}
        sent = normalize_tool_changes(payload)
        self.assertIs(sent["messages"][0], user)
        self.assertEqual(sent["messages"][1]["content"][0], unknown)


class HTTPTests(unittest.TestCase):
    def test_plain_mode_repairs_inline_tools_without_enabling_thinking(self):
        payload = {"model": "Qwen-Ambassador/Qwen4-Max", "max_tokens": 128,
                   "tools": [{"name": "Read", "input_schema": {"type": "object"}}],
                   "messages": [{"role": "system", "content": [
                       {"type": "tool_addition", "tool": {"type": "tool_reference", "name": "Read"}}]}]}
        with servers(mode="json", thinking_enabled=False) as (adapter, fixture):
            self.assertEqual(request(adapter, payload)[0], 200)
            sent = fixture.requests[0][2]
            self.assertEqual(sent["thinking"], {"type": "disabled"})
            self.assertEqual(sent["max_tokens"], 128)
            self.assertIsInstance(sent["messages"][0]["content"], str)
            self.assertEqual(sent["tools"][0]["name"], "Read")

    def test_effort_level_sets_the_budget_on_each_request(self):
        def ask(adapter, **extra):
            payload = {"model": "test", "max_tokens": 16384, "messages": [], **extra}
            self.assertEqual(request(adapter, payload)[0], 200)

        levels = [("low", 4096), ("xhigh", 12288), ("medium", 6144), ("max", 12288), ("high", 8192), ("made-up", 4096)]
        with servers(mode="json") as (adapter, fixture):
            for level, budget in levels:  # one adapter: a mid-session change needs no restart
                with self.subTest(level=level):
                    ask(adapter, output_config={"effort": level})
                    sent = fixture.requests[-1][2]
                    self.assertEqual(sent["thinking"], {"type": "enabled", "budget_tokens": budget})
                    self.assertGreaterEqual(sent["max_tokens"] - budget, 4096)
            for output in (None, {}, {"effort": None}, {"effort": ["low"]}, "high"):
                with self.subTest(output=output):
                    ask(adapter, output_config=output)
                    self.assertEqual(fixture.requests[-1][2]["thinking"]["budget_tokens"], 4096)
            ask(adapter, max_tokens=512, output_config={"effort": "xhigh"})
            self.assertEqual(fixture.requests[-1][2]["max_tokens"], 12288 + 1024)
        with servers(mode="json", budget=6000, follow_effort=False) as (adapter, fixture):
            ask(adapter, output_config={"effort": "xhigh"})
            self.assertEqual(fixture.requests[-1][2]["thinking"]["budget_tokens"], 6000)
        with servers(mode="json", thinking_enabled=False) as (adapter, fixture):
            ask(adapter, output_config={"effort": "xhigh"})
            self.assertEqual(fixture.requests[-1][2]["thinking"], {"type": "disabled"})

    def test_live_http_repair_and_fixed_upstream_auth(self):
        with servers() as (adapter, fixture):
            status, _, raw = request(adapter)
            self.assertEqual(status, 200)
            events = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertEqual([b["type"] for b in assembled(events)], ["thinking", "text"])
            path, headers, payload = fixture.requests[0]
            lowered = {key.lower(): value for key, value in headers.items()}
            self.assertEqual(lowered.get("x-api-key"), "upstream-secret")
            self.assertNotIn("authorization", lowered)
            self.assertEqual(payload["thinking"], {"type": "enabled", "budget_tokens": 4096})

    def test_auth_origin_host_and_unknown_routes_do_not_reach_upstream(self):
        with servers() as (adapter, fixture):
            for headers, route, status in [({"Authorization": "Bearer wrong"}, "/v1/messages", 401),
                                            ({"Origin": "https://example.com"}, "/v1/messages", 403),
                                            ({"Host": "example.com"}, "/v1/messages", 403),
                                            ({}, "/v1/not-an-api", 404)]:
                self.assertEqual(request(adapter, headers=headers, route=route)[0], status)
            self.assertEqual(fixture.requests, [])

    def test_gzip_and_request_limits(self):
        with servers("json", max_body=1024) as (adapter, fixture):
            self.assertEqual(request(adapter, raw=gzip.compress(encode({"model": "test", "max_tokens": 30})),
                                     headers={"Content-Encoding": "gzip"})[0], 200)
            self.assertEqual(fixture.requests[0][2]["max_tokens"], 5120)
            self.assertEqual(request(adapter, raw=gzip.compress(b"x" * 2048), headers={"Content-Encoding": "gzip"})[0], 413)
            self.assertEqual(request(adapter, raw=b"x" * 1025)[0], 413)
            self.assertEqual(request(adapter, raw=b"not-json")[0], 400)
            self.assertEqual(request(adapter, payload={"max_tokens": True})[0], 400)

    def test_upstream_errors_keep_status_retry_and_redact_credentials(self):
        with servers("rate_limit") as (adapter, _):
            status, headers, raw = request(adapter)
            self.assertEqual(status, 429)
            self.assertEqual(headers.get("Retry-After"), "3")
            self.assertNotIn(b"upstream-secret", raw)
            self.assertNotIn(b"local-token", raw)
            self.assertEqual(json.loads(raw)["error"]["type"], "rate_limit_error")

    def test_failed_upstream_request_does_not_poison_next_request(self):
        with servers("rate_limit") as (adapter, fixture):
            self.assertEqual(request(adapter)[0], 429)
            fixture.mode = "stream"
            self.assertEqual(request(adapter)[0], 200)

    def test_redirects_are_refused(self):
        with servers("redirect") as (adapter, fixture):
            self.assertEqual(request(adapter)[0], 502)
            self.assertEqual(len(fixture.requests), 1)

    def test_timeouts_and_wrong_content_type(self):
        with servers("timeout", idle_timeout=0.05) as (adapter, _):
            self.assertEqual(request(adapter)[0], 504)
        with servers("json") as (adapter, _):
            self.assertEqual(request(adapter)[0], 502)

    def test_absolute_deadline_interrupts_dripping_json(self):
        for mode in ("json_drip", "error_drip"):
            with self.subTest(mode=mode), servers(mode, idle_timeout=1, total_timeout=0.05) as (adapter, _):
                began = time.monotonic()
                self.assertEqual(request(adapter, payload={"model": "test", "max_tokens": 8192})[0], 504)
                self.assertLess(time.monotonic() - began, 0.4)

    def test_empty_completion_is_retried_once_then_surfaced(self):
        payload = {"model": "test", "max_tokens": 8192, "stream": True, "messages": []}
        with servers(mode="empty_then_stream") as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 200)
            self.assertEqual(len(fixture.requests), 2)
            events = [json.loads(line[6:]) for line in raw.decode().splitlines() if line.startswith("data: ")]
            self.assertIn({"type": "text", "text": "OK"}, assembled(events))
        with servers(mode="empty") as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 502)
            self.assertIn(b"empty completion", raw)
            self.assertEqual(len(fixture.requests), 2)

    def test_empty_json_message_is_retried_once_then_surfaced(self):
        with servers(mode="empty_json") as (adapter, fixture):
            self.assertEqual(request(adapter, payload={"model": "test", "max_tokens": 8192, "stream": False})[0], 502)
            self.assertEqual(len(fixture.requests), 2)

    def test_nonstream_thinking_only_is_retried_with_thinking_disabled(self):
        payload = {"model": "test", "max_tokens": 8192, "stream": False, "messages": []}
        with servers(mode="thinking_only_then_json") as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 200)
            self.assertEqual(len(fixture.requests), 2)
            self.assertIn({"type": "text", "text": "OK"}, json.loads(raw)["content"])
            self.assertEqual(fixture.requests[0][2]["thinking"], {"type": "enabled", "budget_tokens": 4096})
            self.assertEqual(fixture.requests[1][2]["thinking"], {"type": "disabled"})

    def test_no_tools_thinking_only_stream_retries_with_thinking_disabled(self):
        payload = {"model": "test", "max_tokens": 8192, "stream": True, "tools": [], "messages": []}
        with servers(mode="thinking_only_then_stream") as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 200)
            self.assertEqual(len(fixture.requests), 2)
            events = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertIn({"type": "text", "text": "OK"}, assembled(events))
            self.assertEqual(fixture.requests[0][2]["thinking"], {"type": "enabled", "budget_tokens": 4096})
            self.assertEqual(fixture.requests[1][2]["thinking"], {"type": "disabled"})
        with servers(mode="thinking_only") as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 502)
            self.assertIn(b"empty completion", raw)
            self.assertEqual(len(fixture.requests), 2)
            self.assertEqual(fixture.requests[1][2]["thinking"], {"type": "disabled"})

    def test_no_tools_hold_keeps_thinking_until_text_arrives(self):
        payload = {"model": "test", "max_tokens": 8192, "stream": True, "tools": [], "messages": []}
        with servers(mode="stream") as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 200)
            events = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertEqual([b["type"] for b in assembled(events)], ["thinking", "text"])
            self.assertEqual(fixture.requests[0][2]["thinking"], {"type": "enabled", "budget_tokens": 4096})

    def test_buffer_mode_retries_midstream_drop_and_replays_complete_stream(self):
        with servers(mode="truncated_then_stream", buffer_stream=True) as (adapter, fixture):
            status, _, raw = request(adapter)
            self.assertEqual(status, 200)
            self.assertEqual(len(fixture.requests), 2)
            events = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertEqual(events, repair(BROKEN))
        with servers(mode="stream", buffer_stream=True) as (adapter, fixture):
            status, _, raw = request(adapter)
            self.assertEqual(status, 200)
            self.assertEqual(len(fixture.requests), 1)
            self.assertEqual(list(sse_events(io.BytesIO(raw), time.monotonic() + 1)), repair(BROKEN))

    def test_buffer_mode_exhausted_drop_surfaces_error_without_partial_replay(self):
        with servers(mode="truncated", buffer_stream=True) as (adapter, fixture):
            status, _, raw = request(adapter)
            self.assertEqual(status, 502)
            self.assertEqual(len(fixture.requests), 2)
            self.assertNotIn(b"content_block_start", raw)

    def test_buffer_mode_thinking_only_retries_with_thinking_disabled(self):
        payload = {"model": "test", "max_tokens": 8192, "stream": True, "tools": [], "messages": []}
        with servers(mode="thinking_only_then_stream", buffer_stream=True) as (adapter, fixture):
            status, _, raw = request(adapter, payload)
            self.assertEqual(status, 200)
            self.assertEqual(len(fixture.requests), 2)
            self.assertEqual(fixture.requests[1][2]["thinking"], {"type": "disabled"})
            events = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertIn({"type": "text", "text": "OK"}, assembled(events))

    def test_truncated_tool_call_emits_explicit_actionable_error(self):
        with servers("truncated_tool") as (adapter, _):
            status, _, raw = request(adapter)
            self.assertEqual(status, 200)
            values = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertEqual(values[-1]["type"], "error")
            self.assertIn("truncated a tool call", values[-1]["error"]["message"])
            self.assertIn("smaller", values[-1]["error"]["message"])
            self.assertNotIn("message_stop", [e["type"] for e in values])

    def test_connection_limit_and_recovery(self):
        with servers(max_connections=1) as (adapter, fixture):
            idle = socket.create_connection(("127.0.0.1", adapter.server_port), timeout=1)
            try:
                deadline = time.monotonic() + 1
                while not adapter.connections and time.monotonic() < deadline:
                    time.sleep(0.005)
                self.assertEqual(request(adapter)[0], 503)
                self.assertEqual(fixture.requests, [])
            finally:
                idle.close()
            deadline = time.monotonic() + 1
            while adapter.connections and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertEqual(request(adapter)[0], 200)

    def test_truncation_emits_error_without_faking_success(self):
        with servers("truncated") as (adapter, _):
            status, _, raw = request(adapter)
            values = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertEqual(status, 200)
            self.assertEqual(values[-1]["type"], "error")
            self.assertNotIn("message_stop", [e["type"] for e in values])

    def test_provider_stream_errors_are_preserved_and_redacted(self):
        with servers("stream_error") as (adapter, _):
            _, _, raw = request(adapter)
            values = list(sse_events(io.BytesIO(raw), time.monotonic() + 1))
            self.assertEqual(values[-1]["error"]["type"], "overloaded_error")
            self.assertNotIn(b"upstream-secret", raw)

    def test_nonstream_and_metadata_routes(self):
        with servers("json") as (adapter, fixture):
            _, _, raw = request(adapter, payload={"model": "test", "max_tokens": 8192})
            self.assertEqual([b["type"] for b in json.loads(raw)["content"]], ["thinking", "text"])
            self.assertEqual(json.loads(request(adapter, route="/v1/models", method="GET")[2])["data"][0]["id"], "test")
            self.assertEqual(json.loads(request(adapter, route="/v1/messages/count_tokens", payload={"model": "test"})[2]), {"input_tokens": 10})

            self.assertNotIn("thinking", fixture.requests[-1][2])

    def test_oversized_images_are_elided_before_upstream(self):
        big = "A" * 200000
        small = "B" * 1000
        payload = {"model": "test", "max_tokens": 8192, "stream": True, "messages": [
            {"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": big}},
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": small}},
                {"type": "text", "text": "check"}]},
            {"role": "user", "content": [
                {"tool_use_id": "t1", "type": "tool_result", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": big}}]}]}]}
        with servers() as (adapter, fixture):
            self.assertEqual(request(adapter, payload=payload)[0], 200)
        sent = fixture.requests[0][2]
        blocks = [block for message in sent["messages"] for block in message["content"]
                  if not isinstance(block.get("content"), list)]
        for message in sent["messages"]:
            for block in message["content"]:
                if isinstance(block.get("content"), list):
                    blocks.extend(block["content"])
        self.assertNotIn(big, json.dumps(sent))
        self.assertIn(small, json.dumps(sent))
        elided = [block for block in blocks if block["type"] == "text" and "image elided" in block.get("text", "")]
        self.assertEqual(len(elided), 2)
        self.assertIn("200,000", elided[0]["text"])

    def test_limit_images_preserves_structure_and_small_payloads(self):
        nested = {"a": [{"type": "image", "source": {"type": "base64", "data": "x" * 10}}, 1, "keep"],
                  "b": {"type": "text", "text": "untouched"}}
        self.assertEqual(limit_images(nested, 100), nested)
        oversized = {"type": "image", "source": {"type": "base64", "data": "x" * 101}}
        replaced = limit_images([oversized], 100)
        self.assertEqual(replaced[0]["type"], "text")
        self.assertNotIn("x" * 101, json.dumps(replaced))



class LifecycleTests(unittest.TestCase):
    def launch(self, directory, wait):
        root = Path(directory)
        child = root / "child.py"
        record = root / "record.json"
        child.write_text('''import hashlib,json,os,socket,time
from pathlib import Path
from urllib.parse import urlsplit
url=urlsplit(os.environ['ANTHROPIC_BASE_URL'])
with socket.create_connection((url.hostname,url.port),timeout=1): pass
Path(os.environ['PROBE_RECORD']).write_text(json.dumps({'port':url.port,'pid':os.getpid(),'upstream_key_present':'ANTHROPIC_API_KEY' in os.environ,'token_hash':hashlib.sha256(os.environ['ANTHROPIC_AUTH_TOKEN'].encode()).hexdigest()}))
if os.environ['PROBE_WAIT']=='1':
 while True: time.sleep(.1)
''')
        code = "from adapter import Config,run_session;from pathlib import Path;import sys;raise SystemExit(run_session(sys.argv[1:],Config('upstream-secret','local-token-'+str(__import__('os').getpid())),Path('.'),Path(sys.executable)))"
        env = os.environ.copy()
        env.update({"PYTHONPATH": str(ROOT), "PROBE_RECORD": str(record), "PROBE_WAIT": "1" if wait else "0",
                    "ANTHROPIC_API_KEY": "upstream-secret"})
        process = subprocess.Popen([sys.executable, "-c", code, str(child)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        deadline = time.monotonic() + 4
        while not record.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        if not record.exists():
            process.kill()
            stdout, stderr = process.communicate()
            self.fail("Child failed to start: " + stderr.decode())
        return process, json.loads(record.read_text())

    def assert_closed(self, port):
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", port), timeout=0.2)

    def test_exit_cleanup_and_upstream_secret_not_in_cli_environment(self):
        with tempfile.TemporaryDirectory() as root:
            process, record = self.launch(root, False)
            process.communicate(timeout=4)
            self.assertEqual(process.returncode, 0)
            self.assertFalse(record["upstream_key_present"])
            self.assert_closed(record["port"])

    def test_concurrent_sessions_and_signal_cleanup(self):
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            processes = []
            try:
                for root in (first, second):
                    processes.append(self.launch(root, True))
                self.assertNotEqual(processes[0][1]["port"], processes[1][1]["port"])
                self.assertNotEqual(processes[0][1]["token_hash"], processes[1][1]["token_hash"])
            finally:
                for process, record in processes:
                    process.terminate()
                    process.communicate(timeout=12)
                    self.assertEqual(process.returncode, 143)
                    self.assert_closed(record["port"])
                    with self.assertRaises(ProcessLookupError):
                        os.kill(record["pid"], 0)


class WrapperRegressionTests(unittest.TestCase):
    def test_invalid_budgets_and_detached_modes_fail_before_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            cases = [(["--bg"], "4096", "foreground"), ([], "not-an-integer", "integer"),
                     ([], "0", "between 1024"), ([], "20000", "between 1024")]
            for args, budget, message in cases:
                with self.subTest(args=args, budget=budget):
                    env = {"PATH": os.environ.get("PATH", ""), "HOME": directory,
                           "CLAUDE_QWEN_THINKING_BUDGET": budget, "ANTHROPIC_API_KEY": "fixture-key"}
                    result = subprocess.run([sys.executable, str(ROOT / "adapter.py"), *args],
                                            env=env, capture_output=True, text=True, timeout=3)
                    self.assertEqual(result.returncode, 1)
                    self.assertIn(message, result.stderr)



if __name__ == "__main__":
    unittest.main(verbosity=2)
