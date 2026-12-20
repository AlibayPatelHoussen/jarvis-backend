"""
llm/ollama.py
=============
Connexion au modèle IA local via Ollama (gratuit, tourne sur ta machine).

Responsabilité unique : parler à l'API HTTP d'Ollama.

Deux façons de l'utiliser :
- ask()  : une question → une réponse texte (simple)
- chat() : liste de messages + outils optionnels, avec streaming
           optionnel. Retourne le message complet du modèle, y compris
           les appels d'outils ("tool_calls") qu'il a décidé de faire.

Pourquoi urllib et pas requests ?
- urllib est dans la stdlib Python (pas de dépendance externe)
"""

import json
import re
import urllib.error
import urllib.request
from typing import Callable, Iterator, Optional

from config import settings


class OllamaError(Exception):
    """Erreur spécifique à Ollama."""
    pass


class OllamaToolsUnsupported(OllamaError):
    """Le modèle installé ne sait pas appeler d'outils."""
    pass


class OllamaModelMissing(OllamaError):
    """Le modèle demandé n'est pas installé dans Ollama."""
    pass


# Débuts de réponse qui annoncent peut-être un appel d'outil écrit en texte
_TOOL_TEXT_STARTS = ("{", "[", "`", "<")
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)
_TOOL_TAG = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.DOTALL)


def parse_text_tool_calls(content: str, names: set[str]) -> list[dict]:
    """
    Appels d'outils écrits en texte au lieu du champ "tool_calls".

    Les petits modèles (qwen2.5:3b...) écrivent parfois
    {"name": "souvenirs", "arguments": {}} comme réponse : sans ça,
    l'utilisateur recevait ce JSON au lieu d'une phrase.

    Formats reconnus : objet ou liste JSON, bloc ```json```, balises
    <tool_call>. Seuls les outils connus (names) comptent.

    Returns:
        Les appels au format Jarvis, ou [] si ce n'est pas un appel d'outil.
    """
    text = (content or "").strip()
    if not text or not text.startswith(_TOOL_TEXT_STARTS):
        return []
    fence = _FENCE.match(text)
    if fence:
        text = fence.group(1)
    tags = _TOOL_TAG.findall(text)
    chunks = tags if tags else [text]
    items = []
    for chunk in chunks:
        try:
            value = json.loads(chunk)
        except ValueError:
            return []
        items += value if isinstance(value, list) else [value]
    calls = []
    for item in items:
        if not isinstance(item, dict):
            return []
        fn = item.get("function") if isinstance(item.get("function"), dict) else item
        name = fn.get("name")
        args = fn.get("arguments", fn.get("parameters", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args or "{}")
            except ValueError:
                return []
        if name not in names or not isinstance(args, dict):
            return []
        calls.append({"function": {"name": name, "arguments": args}})
    return calls


def _tool_names(tools: Optional[list[dict]]) -> set[str]:
    return {(t.get("function") or {}).get("name") for t in tools or []} - {None}


class Ollama:
    """
    Client pour communiquer avec Ollama.

    Usage :
        ollama = Ollama()
        print(ollama.ask("Bonjour !"))

        reply = ollama.chat(
            [{"role": "user", "content": "Bonjour"}],
            on_token=lambda t: print(t, end="", flush=True),
        )
    """

    def __init__(
        self,
        host: str = None,
        model: str = None,
        num_ctx: int = None,
    ):
        """
        Args:
            host    : URL d'Ollama (défaut : settings.OLLAMA_HOST)
            model   : Nom du modèle (défaut : settings.OLLAMA_MODEL)
            num_ctx : Taille du contexte (défaut : settings.OLLAMA_NUM_CTX)
        """
        self.host = (host or settings.OLLAMA_HOST).rstrip("/")
        self.model = model or settings.OLLAMA_MODEL
        self.num_ctx = num_ctx or settings.OLLAMA_NUM_CTX

    # ─────────────────────────────────────────
    # État du serveur
    # ─────────────────────────────────────────

    def is_available(self) -> bool:
        """True si Ollama répond."""
        try:
            req = urllib.request.Request(f"{self.host}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status == 200
        except Exception:
            return False

    def get_models(self) -> list[str]:
        """Liste des modèles installés, ex: ["mistral:latest", "qwen2.5:7b"]."""
        try:
            req = urllib.request.Request(f"{self.host}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            return []

    def has_model(self, name: str = None) -> bool:
        """
        True si le modèle est installé.
        "mistral" correspond à "mistral:latest".
        """
        name = name or self.model
        wanted = name if ":" in name else f"{name}:latest"
        return any(m == name or m == wanted for m in self.get_models())

    # ─────────────────────────────────────────
    # Conversation
    # ─────────────────────────────────────────

    def ask(
        self,
        message: str,
        system_prompt: str = "",
        history: list[dict] = None,
        timeout: int = 120,
    ) -> str:
        """
        Envoie un message et retourne la réponse texte.

        Raises:
            OllamaError : Si Ollama n'est pas disponible ou renvoie une erreur
        """
        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": message})
        return self.chat(messages, timeout=timeout)["content"]

    def chat(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        on_token: Optional[Callable[[str], None]] = None,
        timeout: int = 300,
    ) -> dict:
        """
        Envoie une conversation au modèle.

        Args:
            messages : [{"role": "system"|"user"|"assistant"|"tool", ...}]
            tools    : Schémas des outils (format Ollama / OpenAI)
            on_token : Si fourni, la réponse est streamée et chaque
                       morceau de texte est passé à cette fonction.
            timeout  : Secondes avant abandon

        Returns:
            {"role": "assistant", "content": str, "tool_calls": list}

        Raises:
            OllamaToolsUnsupported : le modèle ne gère pas les outils
            OllamaModelMissing     : le modèle n'est pas installé
            OllamaError            : toute autre erreur
        """
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": on_token is not None,
            "options": {
                "temperature": 0.7,
                # Taille du contexte (prompt système + historique).
                # Trop petite, Ollama coupe le DÉBUT : le prompt
                # système et les faits connus sont perdus.
                "num_ctx": self.num_ctx,
            },
        }
        if tools:
            payload["tools"] = tools

        req = urllib.request.Request(
            f"{self.host}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        names = _tool_names(tools)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if on_token is None:
                    data = json.loads(resp.read().decode("utf-8"))
                    reply = self._normalize(data.get("message") or {})
                else:
                    reply = self._read_stream(resp, on_token, hold=bool(names))
            if not reply["tool_calls"] and names:
                calls = parse_text_tool_calls(reply["content"], names)
                if calls:
                    reply = {"role": "assistant", "content": "", "tool_calls": calls}
            if on_token is not None and reply.get("held"):
                on_token(reply["held"])
            reply.pop("held", None)
            return reply

        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            self._raise_http_error(e.code, body)
        except urllib.error.URLError as e:
            raise OllamaError(
                f"Ollama n'est pas accessible sur {self.host} ({e.reason}). "
                "Lancez-le avec : ollama serve"
            )
        except OllamaError:
            raise
        except Exception as e:
            raise OllamaError(f"Erreur inattendue : {e}")

    # ─────────────────────────────────────────
    # Embeddings (mémoire par le sens)
    # ─────────────────────────────────────────

    def embed(self, texts: list[str], model: str = None, timeout: int = 60) -> list[list[float]]:
        """
        Transforme des textes en vecteurs (embeddings) : des nombres qui
        représentent leur sens. Toute la liste passe dans le modèle en une
        seule fois (batching) : 30 textes coûtent presque autant qu'un seul.

        Args:
            texts : Textes à transformer
            model : Modèle d'embeddings (défaut : settings.OLLAMA_EMBED_MODEL)

        Returns:
            Un vecteur par texte, dans le même ordre

        Raises:
            OllamaModelMissing : le modèle d'embeddings n'est pas installé
            OllamaError        : toute autre erreur
        """
        if not texts:
            return []
        model = model or settings.OLLAMA_EMBED_MODEL
        payload = {
            "model": model,
            "input": list(texts),
            # Le modèle reste chargé 30 min : pas de rechargement à chaque message
            "keep_alive": "30m",
        }
        req = urllib.request.Request(
            f"{self.host}/api/embed",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace")
            if "not found" in body.lower():
                raise OllamaModelMissing(
                    f"Le modèle d'embeddings '{model}' n'est pas installé. "
                    f"Installez-le avec : ollama pull {model}"
                )
            raise OllamaError(f"Ollama a retourné une erreur {e.code} : {body}")
        except urllib.error.URLError as e:
            raise OllamaError(f"Ollama n'est pas accessible sur {self.host} ({e.reason}).")
        except Exception as e:
            raise OllamaError(f"Erreur inattendue : {e}")
        vectors = data.get("embeddings") or []
        if len(vectors) != len(texts):
            raise OllamaError(f"Ollama a renvoyé {len(vectors)} vecteurs pour {len(texts)} textes.")
        return vectors

    # ─────────────────────────────────────────
    # Interne
    # ─────────────────────────────────────────

    def _read_stream(self, resp, on_token: Callable[[str], None], hold: bool = False) -> dict:
        """
        Lit la réponse streamée (une ligne JSON par morceau).

        hold : avec des outils, une réponse qui commence comme du JSON
        ("{", "[", "```", "<tool_call>") est gardée jusqu'à la fin au lieu
        d'être streamée : c'est peut-être un appel d'outil écrit en texte.
        Le texte gardé est renvoyé dans "held" (à envoyer s'il n'en est pas un).
        """
        content = []
        tool_calls = []
        holding = None  # None : pas encore décidé
        for chunk in self._iter_json_lines(resp):
            if chunk.get("error"):
                self._raise_http_error(500, json.dumps(chunk))
            message = chunk.get("message") or {}
            piece = message.get("content") or ""
            if piece:
                content.append(piece)
                if holding is None:
                    start = "".join(content).lstrip()
                    if start:
                        holding = hold and start.startswith(_TOOL_TEXT_STARTS)
                        if not holding:
                            on_token("".join(content))
                elif not holding:
                    on_token(piece)
            tool_calls.extend(message.get("tool_calls") or [])
            if chunk.get("done"):
                break
        reply = self._normalize({
            "content": "".join(content),
            "tool_calls": tool_calls,
        })
        if holding and not tool_calls:
            reply["held"] = reply["content"]
        return reply

    @staticmethod
    def _iter_json_lines(resp) -> Iterator[dict]:
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").strip()
            if line:
                yield json.loads(line)

    @staticmethod
    def _normalize(message: dict) -> dict:
        """Message assistant au format stable utilisé par Jarvis."""
        calls = []
        for call in message.get("tool_calls") or []:
            fn = call.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):  # certains modèles renvoient du texte JSON
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            calls.append({"function": {"name": fn.get("name", ""), "arguments": args}})
        return {
            "role": "assistant",
            "content": message.get("content") or "",
            "tool_calls": calls,
        }

    def _raise_http_error(self, code: int, body: str) -> None:
        text = body.lower()
        if "does not support tools" in text:
            raise OllamaToolsUnsupported(
                f"Le modèle '{self.model}' ne sait pas utiliser d'outils."
            )
        if "not found" in text and "model" in text:
            raise OllamaModelMissing(
                f"Le modèle '{self.model}' n'est pas installé. "
                f"Installez-le avec : ollama pull {self.model}"
            )
        raise OllamaError(f"Ollama a retourné une erreur {code} : {body}")
