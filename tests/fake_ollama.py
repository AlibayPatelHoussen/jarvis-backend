"""
tests/fake_ollama.py
====================
Faux serveur Ollama pour les tests.

Il imite l'API HTTP réelle (/api/tags, /api/chat, streaming en
JSON ligne par ligne, appels d'outils, /api/embed) : le vrai client
HTTP de Jarvis est donc testé sans avoir besoin d'Ollama ni d'un modèle.

Les embeddings (fake_embed) rangent les textes par sujet : deux textes
qui parlent du même sujet ont des vecteurs proches, même sans mot commun
("code wifi" et "mot de passe de la box").

Usage :
    with FakeOllama() as server:
        server.replies.append({"content": "Bonjour !"})
        client = Ollama(host=server.url)
"""

import json
import math
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Sujets du faux modèle d'embeddings : un mot d'un sujet allume sa dimension
TOPICS = [
    ("wifi", "wi-fi", "box", "internet", "réseau", "mot de passe", "routeur"),
    ("courses", "acheter", "lait", "pain", "supermarché", "frigo", "manger"),
    ("chat", "chien", "animal", "vétérinaire", "croquettes"),
    ("voiture", "garage", "pneus", "vidange", "conduire"),
    ("musique", "guitare", "piano", "concert", "chanson"),
    ("anniversaire", "cadeau", "fête", "gâteau"),
]
HASHED_DIMS = 16


def fake_embed(text: str) -> list[float]:
    """Vecteur déterministe : sujets (poids 1) + mots hachés (poids faible)."""
    low = text.lower()
    vec = [1.0 if any(word in low for word in topic) else 0.0 for topic in TOPICS]
    extra = [0.0] * HASHED_DIMS
    for word in low.split():
        extra[zlib.crc32(word.encode()) % HASHED_DIMS] += 0.15
    vec += extra
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


class FakeOllama:
    def __init__(self, models=("mistral:latest",), supports_tools=True):
        self.models = list(models)
        self.supports_tools = supports_tools
        # Réponses à renvoyer, dans l'ordre. Chaque réponse est un dict
        # {"content": str, "tool_calls": [...]} ou {"error": str, "status": int}
        self.replies: list[dict] = []
        # Requêtes /api/chat reçues (payload JSON)
        self.requests: list[dict] = []
        # Requêtes /api/embed reçues (payload JSON)
        self.embed_requests: list[dict] = []
        self._server = None

    @property
    def url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body, content_type="application/json"):
                data = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/api/tags":
                    models = [{"name": m} for m in fake.models]
                    self._send(200, json.dumps({"models": models}))
                else:
                    self._send(404, "{}")

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(length) or b"{}")
                embed = self.path == "/api/embed"
                (fake.embed_requests if embed else fake.requests).append(payload)

                model = payload.get("model", "")
                known = model in fake.models or f"{model}:latest" in fake.models
                if not known:
                    self._send(404, json.dumps({"error": f"model '{model}' not found"}))
                    return
                if embed:
                    texts = payload.get("input") or []
                    texts = [texts] if isinstance(texts, str) else texts
                    self._send(200, json.dumps(
                        {"model": model, "embeddings": [fake_embed(t) for t in texts]}))
                    return
                if payload.get("tools") and not fake.supports_tools:
                    self._send(400, json.dumps(
                        {"error": f"registry.ollama.ai/library/{model} does not support tools"}
                    ))
                    return

                reply = fake.replies.pop(0) if fake.replies else {"content": "ok"}
                if "error" in reply:
                    self._send(reply.get("status", 500), json.dumps({"error": reply["error"]}))
                    return

                message = {
                    "role": "assistant",
                    "content": reply.get("content", ""),
                }
                if reply.get("tool_calls"):
                    message["tool_calls"] = reply["tool_calls"]

                if not payload.get("stream"):
                    self._send(200, json.dumps({"message": message, "done": True}))
                    return

                # Streaming : un morceau par mot, puis le message final
                lines = []
                words = message["content"].split(" ")
                for i, word in enumerate(words):
                    piece = word if i == len(words) - 1 else word + " "
                    lines.append({"message": {"role": "assistant", "content": piece},
                                  "done": False})
                if message.get("tool_calls"):
                    lines.append({"message": {"role": "assistant", "content": "",
                                              "tool_calls": message["tool_calls"]},
                                  "done": False})
                lines.append({"message": {"role": "assistant", "content": ""},
                              "done": True})
                body = "\n".join(json.dumps(line) for line in lines) + "\n"
                self._send(200, body, "application/x-ndjson")

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
        ).start()
        return self

    def __exit__(self, *args):
        self._server.shutdown()
        self._server.server_close()
        return False
