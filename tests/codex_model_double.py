"""A stand-in for the model server Codex talks to, for the live runs of the hook checks (codex_live_checks.py).

It answers each responses request with the next response of a fixed list and logs every request body, so a run makes
the same tool calls every time and spends no Codex usage. Once the list runs out it answers with a closing message in
Korean, the reply language settings.json sets, so the reply-language check has nothing to continue.
"""

from __future__ import annotations

import gzip
import json
import threading
from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from typing import Any, Union, final

_LOCAL_HOST = "127.0.0.1"
_RESPONSES_PATH = "/responses"
_MODELS_PATH = "/v1/models"
_GZIP_ENCODING = "gzip"
_EVENT_STREAM = "text/event-stream"
_JSON_TYPE = "application/json"
_CLOSING_TEXT = "끝났습니다."
_TYPE_KEY = "type"
_CODE_TOOL = "exec"
_CODE_CALL_PREFIX = "code-"
_FUNCTION_CALL = "function_call"
_CUSTOM_TOOL_CALL = "custom_tool_call"
_TOOL_CALL_TYPES = frozenset({_FUNCTION_CALL, _CUSTOM_TOOL_CALL})
CALL_ID_KEY = "call_id"
_INPUT_KEY = "input"
OUTPUT_KEY = "output"
PATCH_TOOL = "apply_patch"
SHELL_TOOL = "exec_command"
WRITE_STDIN_TOOL = "write_stdin"
_YIELD_TIME_KEY = "yield_time_ms"
_NOT_FOUND_BODY = json.dumps({"error": "not here"}).encode()
_NO_USAGE = {
    "input_tokens": 0,
    "input_tokens_details": None,
    "output_tokens": 0,
    "output_tokens_details": None,
    "total_tokens": 0,
}

_Items = Sequence[dict[str, Any]]
Reply = Union[_Items, Callable[[list[dict[str, Any]]], _Items]]
"""A response's output items, or a function that makes them from the request's input, for a call that needs a value
Codex returned earlier, such as the id of a running process."""


def _make_response(response_id: str, items: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events of one streamed model response that ends with the given output items."""
    item_events = [{_TYPE_KEY: "response.output_item.done", "item": item} for item in items]

    return [
        {_TYPE_KEY: "response.created", "response": {"id": response_id}},
        *item_events,
        {_TYPE_KEY: "response.completed", "response": {"id": response_id, "usage": _NO_USAGE}},
    ]


def make_message(text: str) -> dict[str, Any]:
    return {
        _TYPE_KEY: "message",
        "role": "assistant",
        "id": "message",
        "content": [{_TYPE_KEY: "output_text", "text": text}],
    }


def make_shell_call(call_id: str, command: str, **options: Any) -> dict[str, Any]:
    """A call of Codex's shell tool, which reaches the hooks as Bash, with the tool's other arguments, such as the folder
    to run in (workdir), as `options`."""
    return make_tool_call(call_id, SHELL_TOOL, {"cmd": command, **options})


def make_stdin_call(call_id: str, session_id: int, text: str, wait_milliseconds: int) -> dict[str, Any]:
    """A call that types `text` into the process an earlier shell call started, waiting up to `wait_milliseconds` for
    its output."""
    arguments = {"session_id": session_id, "chars": text, _YIELD_TIME_KEY: wait_milliseconds}

    return make_tool_call(call_id, WRITE_STDIN_TOOL, arguments)


def make_tool_call(call_id: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {_TYPE_KEY: _FUNCTION_CALL, CALL_ID_KEY: call_id, "name": name, "arguments": json.dumps(arguments)}


def make_patch_call(call_id: str, patch: str) -> dict[str, Any]:
    """A call of Codex's patch tool, apply_patch, which takes the patch text as its whole input."""
    return {_TYPE_KEY: _CUSTOM_TOOL_CALL, CALL_ID_KEY: call_id, "name": PATCH_TOOL, _INPUT_KEY: patch}


def wrap_in_code_tool(items: _Items) -> list[dict[str, Any]]:
    """The same calls made the way Codex has a real model make them: one call of its code tool whose script calls each
    tool in order and returns each result, or the error a refusal raises, under the call's own id."""
    calls = [item for item in items if item[_TYPE_KEY] in _TOOL_CALL_TYPES]
    others = [item for item in items if item[_TYPE_KEY] not in _TOOL_CALL_TYPES]
    statements = "".join(_make_code_statement(item) for item in calls)
    script = f"const results = {{}};{statements} text(JSON.stringify(results));"
    code_call = {
        _TYPE_KEY: _CUSTOM_TOOL_CALL,
        CALL_ID_KEY: f"{_CODE_CALL_PREFIX}{calls[0][CALL_ID_KEY]}" if calls else "",
        "name": _CODE_TOOL,
        _INPUT_KEY: script,
    }

    return [*others, code_call] if calls else list(items)


def _make_code_statement(item: dict[str, Any]) -> str:
    """A tool call as a statement of the code tool's script; a function call's arguments are already a JSON object."""
    key = json.dumps(item[CALL_ID_KEY])
    argument = json.dumps(item[_INPUT_KEY]) if item[_TYPE_KEY] == _CUSTOM_TOOL_CALL else item["arguments"]
    call = f"tools.{item['name']}({argument})"

    return f" try {{ results[{key}] = await {call}; }} catch (error) {{ results[{key}] = 'ERR ' + error; }}"


def read_code_results(item: dict[str, Any]) -> dict[str, Any]:
    """The results a wrap_in_code_tool script returned, by call id, from the code tool's output item; nothing for any
    other item."""
    parts = item.get(OUTPUT_KEY) if str(item.get(CALL_ID_KEY, "")).startswith(_CODE_CALL_PREFIX) else None
    text = parts[-1].get("text", "") if isinstance(parts, list) and parts and isinstance(parts[-1], dict) else ""

    try:
        value = json.loads(text)
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


@final
class ModelDouble:
    """Serves one run's responses on a local port from a background thread while the `with` block runs."""

    def __init__(self, replies: Sequence[Reply]) -> None:
        self._requests: list[dict[str, Any]] = []
        self._replies = list(replies)
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer((_LOCAL_HOST, 0), self._make_handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> ModelDouble:
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    @property
    def url(self) -> str:
        return f"http://{_LOCAL_HOST}:{self._server.server_address[1]}/v1"

    def list_inputs(self) -> list[list[dict[str, Any]]]:
        """The input items of each responses request, in the order Codex sent them."""
        with self._lock:
            bodies = list(self._requests)

        return [body.get(_INPUT_KEY, []) for body in bodies if isinstance(body.get(_INPUT_KEY), list)]

    def _answer(self, body: dict[str, Any]) -> list[dict[str, Any]]:
        """Log the request and answer with the next reply, or the closing message once none is left."""
        with self._lock:
            self._requests.append(body)
            reply = self._replies.pop(0) if self._replies else [make_message(_CLOSING_TEXT)]
            items = reply(body.get(_INPUT_KEY, [])) if callable(reply) else reply

            return _make_response(f"response-{len(self._requests)}", items)

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        double = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *arguments: Any) -> None:
                pass

            def do_GET(self) -> None:
                if self.path.startswith(_MODELS_PATH):
                    self._send(200, _JSON_TYPE, json.dumps({"models": []}).encode())
                else:
                    self._send(404, _JSON_TYPE, _NOT_FOUND_BODY)

            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))

                if self.path.rstrip("/").endswith(_RESPONSES_PATH):
                    events = double._answer(_read_body(raw, self.headers.get("content-encoding")))
                    stream = "".join(f"event: {event[_TYPE_KEY]}\ndata: {json.dumps(event)}\n\n" for event in events)

                    self._send(200, _EVENT_STREAM, stream.encode())
                else:
                    self._send(404, _JSON_TYPE, _NOT_FOUND_BODY)

            def _send(self, status: int, content_type: str, body: bytes) -> None:
                self.send_response(status)
                self.send_header("content-type", content_type)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


def _read_body(raw: bytes, encoding: str | None) -> dict[str, Any]:
    """A request body as JSON, or an empty one Codex never sends, so a broken body shows as a missing request."""
    try:
        value = json.loads(gzip.decompress(raw) if encoding == _GZIP_ENCODING else raw)
    except (OSError, ValueError):
        value = {}
    return value if isinstance(value, dict) else {}
