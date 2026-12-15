"""Small local OpenAI-compatible test double. Never logs message bodies or headers."""

import hashlib
import json
import re
from http.server import BaseHTTPRequestHandler


def reply(path, body):
    if path == "/v1/embeddings" and body.get("model") == "fixture-embedding":
        items = body["input"]
        if isinstance(items, str) or (items and isinstance(items[0], int)):
            items = [items]
        if not items or len(items) > 256:
            raise ValueError("Bad input count")
        data = []
        for i, item in enumerate(items):
            raw = hashlib.shake_256(json.dumps(item).encode()).digest(768)
            vector = [(byte - 127.5) / 2048 for byte in raw]
            data.append({"index": i, "object": "embedding", "embedding": vector})
        return {
            "object": "list",
            "model": body["model"],
            "data": data,
            "usage": {"prompt_tokens": 4, "total_tokens": 4},
        }
    if path == "/v1/chat/completions" and body.get("model") == "fixture-chat":
        text = "\n".join(str(m["content"]) for m in body["messages"])
        markers = re.findall(r"(?:indigo813|saffron419)", text)
        if not markers:
            raise ValueError("No fixture message")
        marker = markers[-1]
        indexes = re.findall(r'<message idx="(\d+)"', text)
        result = {
            "explicit": [
                {
                    "source_indices": [int(indexes[-1]) if indexes else 0],
                    "content": "The pilot prefers " + marker + " for the cabin.",
                }
            ]
        }
        message = {"role": "assistant", "content": json.dumps(result)}
        return {
            "id": "chatcmpl-local",
            "model": body["model"],
            "object": "chat.completion",
            "created": 1,
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 40, "completion_tokens": 26, "total_tokens": 66},
        }
    raise ValueError("Unknown test endpoint or model")


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if (
                not 0 < length <= 1048576
                or self.headers.get("Authorization") != "Bearer " + self.server.key
            ):
                raise ValueError("Bad request")
            doc = json.loads(self.rfile.read(length))
            payload = json.dumps(reply(self.path, doc)).encode()
        except (KeyError, TypeError, ValueError, IndexError):
            self.server.rejected += 1
            self.send_error(400)
            return
        self.server.counts[self.path] += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
