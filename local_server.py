"""Local model server for Jarvis (using ctransformers)."""
from __future__ import annotations

import glob
import json
import os
import sys
import time
import uuid
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Optional

try:
    from ctransformers import AutoModelForCausalLM
except ImportError:
    print("Error: ctransformers not installed.")
    print("Run: pip install ctransformers")
    sys.exit(1)

MODELS_DIR = os.environ.get(
    "JARVIS_MODELS_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "Models"),
)
PREFERRED_MODEL = "Qwen2.5-7B-Instruct-Q4_K_M.gguf"

llm: Optional[AutoModelForCausalLM] = None
model_name: str = "local-model"


def find_gguf_model(preferred: str = PREFERRED_MODEL) -> str:
    """Recursively search MODELS_DIR for .gguf files, prefer the preferred one."""
    matches = glob.glob(os.path.join(MODELS_DIR, "**", "*.gguf"), recursive=True)
    if not matches:
        raise FileNotFoundError(f"No .gguf files found in {MODELS_DIR}")
    for m in matches:
        if os.path.basename(m) == preferred:
            return m
    return matches[0]


class OpenAIHandler(BaseHTTPRequestHandler):

    def log_message(self, fmt, *args):
        pass

    def _send_json(self, obj):
        data = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/v1/models":
            self._send_json({
                "object": "list",
                "data": [{"id": model_name, "object": "model", "owned_by": "local"}],
            })
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path == "/v1/chat/completions":
            self._handle_chat()
        else:
            self.send_error(404)

    def _messages_to_prompt(self, messages):
        parts = []
        for m in messages:
            role = m.get("role", "user")
            content = m.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    c.get("text", "") for c in content if isinstance(c, dict)
                )
            tag = "<|" + role + "|>"
            parts.append(tag + "\n" + content + "<|end|>")
        parts.append("<|assistant|>\n")
        return "".join(parts)

    def _handle_chat(self):
        global llm
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length))
            messages = body.get("messages", [])
            max_tokens = body.get("max_tokens", 512)
            temperature = body.get("temperature", 0.4)

            prompt = self._messages_to_prompt(messages)
            text = llm(prompt, max_new_tokens=max_tokens, temperature=temperature)
            if isinstance(text, list):
                text = text[0].get("generated_text", "")
            text = text.strip()

            self._send_json({
                "id": "local-" + uuid.uuid4().hex[:8],
                "object": "chat.completion",
                "model": model_name,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }],
                "usage": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            })
        except Exception as exc:
            print("Fehler: " + str(exc))
            self.send_error(500, str(exc))


def main():
    global llm, model_name
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="")
    parser.add_argument("--port", type=int, default=1234)
    parser.add_argument("--threads", type=int, default=8)
    args = parser.parse_args()

    model_path = args.model or find_gguf_model()
    model_name = os.path.basename(model_path)
    print("Lade Modell: " + model_path)
    llm = AutoModelForCausalLM.from_pretrained(
        model_path,
        model_type="llama",
        threads=args.threads,
    )
    print("Modell geladen! Server laeuft auf http://localhost:" + str(args.port))

    server = HTTPServer(("0.0.0.0", args.port), OpenAIHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer gestoppt.")
        server.server_close()


if __name__ == "__main__":
    main()
