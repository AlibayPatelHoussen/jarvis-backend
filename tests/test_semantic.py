"""
tests/test_semantic.py
======================
Mémoire par le sens : embeddings (Ollama /api/embed), base vectorielle
(SQLite + sqlite-vec, ou calcul en Python), batching, et leur usage par
le Brain (faits et notes pertinents dans le prompt) et par chercher_notes.
"""

import sqlite3

import pytest

from config import settings
from core import semantic as semantic_module
from core.brain import Brain
from core.environment import Environment
from core.memory import LongTermMemory
from core.semantic import SemanticMemory, VectorStore
from core.toolset import build_tools
from llm.ollama import Ollama, OllamaModelMissing
from tests.fake_ollama import FakeOllama, fake_embed
from tools.tasks import TaskStore


def _sqlite_vec_loads() -> bool:
    if semantic_module.sqlite_vec is None:
        return False
    try:
        conn = sqlite3.connect(":memory:")
        conn.enable_load_extension(True)
        semantic_module.sqlite_vec.load(conn)
        return True
    except (AttributeError, sqlite3.Error):
        return False


BACKENDS = [
    pytest.param(True, id="sqlite-vec", marks=pytest.mark.skipif(
        not _sqlite_vec_loads(), reason="sqlite-vec indisponible")),
    pytest.param(False, id="python"),
]


@pytest.fixture
def server():
    with FakeOllama(models=("mistral:latest", "bge-m3:latest")) as fake:
        yield fake


@pytest.fixture
def llm(server):
    return Ollama(host=server.url, model="mistral")


def _env(tmp_path):
    return Environment(os_name="Linux", os_version="6", hostname="nexus", user="srv",
                       shell="/bin/bash", cwd=tmp_path, workspace=tmp_path, programs={})


# ─────────────────────────────────────────────
# Client Ollama
# ─────────────────────────────────────────────

def test_embed_sends_every_text_in_one_request(llm, server):
    vectors = llm.embed(["code wifi", "acheter du lait", "mon chat"], model="bge-m3")
    assert len(vectors) == 3 and vectors[0] == fake_embed("code wifi")
    assert len(server.embed_requests) == 1
    assert server.embed_requests[0]["input"] == ["code wifi", "acheter du lait", "mon chat"]
    assert server.embed_requests[0]["model"] == "bge-m3"
    assert llm.embed([]) == []


def test_embed_missing_model(llm):
    with pytest.raises(OllamaModelMissing, match="ollama pull nomic-embed-text"):
        llm.embed(["bonjour"], model="nomic-embed-text")


# ─────────────────────────────────────────────
# Base vectorielle
# ─────────────────────────────────────────────

@pytest.mark.parametrize("use_extension", BACKENDS)
def test_vector_store_finds_closest_by_meaning(tmp_path, use_extension):
    store = VectorStore(tmp_path / "m.db", use_extension=use_extension)
    assert store.backend == ("sqlite-vec" if use_extension else "python")
    texts = {"1": "Code wifi : 1234", "2": "Acheter du lait et du pain", "3": "Vidange voiture"}
    store.put("note", "bge-m3", [(ref, t, fake_embed(t)) for ref, t in texts.items()])

    hits = store.search("note", "bge-m3", fake_embed("mot de passe de la box ?"), k=2)
    assert hits[0][0] == "1" and hits[0][1] > 0.6
    close = store.search("note", "bge-m3", fake_embed("box internet"), k=3, min_score=0.6)
    assert [ref for ref, _ in close] == ["1"]
    # Un autre modèle (autres vecteurs) n'est jamais mélangé
    assert store.search("note", "autre", fake_embed("wifi"), k=3) == []


def test_vector_store_stale_and_prune(tmp_path):
    store = VectorStore(tmp_path / "m.db")
    store.put("fact", "bge-m3", [("a", "J'ai un chat", fake_embed("J'ai un chat"))])
    assert store.stale("fact", {"a": "J'ai un chat", "b": "J'aime le piano"}, "bge-m3") == ["b"]
    assert store.stale("fact", {"a": "J'ai deux chats"}, "bge-m3") == ["a"]
    assert store.stale("fact", {"a": "J'ai un chat"}, "autre-modele") == ["a"]
    assert store.prune("fact", keep=set()) == 1
    assert store.search("fact", "bge-m3", fake_embed("chat")) == []


# ─────────────────────────────────────────────
# Batching
# ─────────────────────────────────────────────

def test_prepare_embeds_query_and_new_texts_in_one_pass(tmp_path, llm, server):
    memory = SemanticMemory(tmp_path / "m.db", llm, model="bge-m3", enabled=True)
    notes = {"1": "Code wifi : 1234", "2": "Acheter du lait"}
    facts = {"fact_1": "J'ai un chat"}

    query = memory.prepare({"note": notes, "fact": facts}, "mot de passe de la box ?")
    assert query == fake_embed("mot de passe de la box ?")
    assert [r["input"] for r in server.embed_requests] == [
        ["mot de passe de la box ?", "Code wifi : 1234", "Acheter du lait", "J'ai un chat"]]
    assert memory.search("note", query, k=1)[0][0] == "1"

    # Déjà rangés : seule la question passe dans le modèle
    memory.prepare({"note": notes, "fact": facts}, "et le lait ?")
    assert server.embed_requests[-1]["input"] == ["et le lait ?"]

    # Note modifiée → recalculée ; note supprimée → retirée de la base
    notes = {"1": "Code wifi : 9876"}
    query = memory.prepare({"note": notes, "fact": facts}, "wifi ?")
    assert server.embed_requests[-1]["input"] == ["wifi ?", "Code wifi : 9876"]
    assert [ref for ref, _ in memory.search("note", query, k=5)] == ["1"]


def test_prepare_sends_batches(tmp_path, llm, server):
    memory = SemanticMemory(tmp_path / "m.db", llm, model="bge-m3", enabled=True, batch=2)
    notes = {str(i): f"note {i}" for i in range(5)}
    memory.prepare({"note": notes}, "question")
    assert [len(r["input"]) for r in server.embed_requests] == [2, 2, 2]


def test_unavailable_model_falls_back_and_waits(tmp_path, server, monkeypatch):
    llm = Ollama(host=server.url, model="mistral")
    memory = SemanticMemory(tmp_path / "m.db", llm, model="absent", enabled=True)
    assert memory.prepare({"note": {"1": "wifi"}}, "box") is None
    assert "ollama pull absent" in memory.last_error
    # En pause : pas de nouvel essai à chaque message
    assert memory.prepare({"note": {"1": "wifi"}}, "box") is None
    assert len(server.embed_requests) == 1
    # Passé le délai, on réessaie
    monkeypatch.setattr(semantic_module, "RETRY_AFTER_S", 0)
    memory._down_until = 0
    memory.model = "bge-m3"
    assert memory.prepare({"note": {"1": "wifi"}}, "box") is not None


def test_disabled_never_calls_ollama(tmp_path, llm, server):
    memory = SemanticMemory(tmp_path / "m.db", llm, model="bge-m3", enabled=False)
    assert memory.prepare({"note": {"1": "wifi"}}, "box") is None
    assert server.embed_requests == []


# ─────────────────────────────────────────────
# Brain
# ─────────────────────────────────────────────

def _brain(tmp_path, llm):
    return Brain(llm=llm, long_term=LongTermMemory(db_path=tmp_path / "m.db"),
                 environment=_env(tmp_path),
                 semantic=SemanticMemory(tmp_path / "m.db", llm, model="bge-m3", enabled=True))


def test_brain_puts_related_note_in_prompt(tmp_path, llm, server):
    brain = _brain(tmp_path, llm)
    brain.tasks.add_note("1234-ABCD", title="Code wifi")
    brain.tasks.add_note("Acheter du lait et des croquettes")
    server.replies.append({"content": "C'est 1234-ABCD."})

    assert brain.process("C'est quoi le mot de passe de la box ?") == "C'est 1234-ABCD."
    system = server.requests[0]["messages"][0]["content"]
    assert "Notes de l'utilisateur qui semblent liées" in system
    assert "Code wifi : 1234-ABCD" in system
    assert "lait" not in system
    # Question et notes rangées dans le même passage du modèle d'embeddings
    assert len(server.embed_requests) == 1 and len(server.embed_requests[0]["input"]) == 3


def test_brain_keeps_only_relevant_facts(tmp_path, llm, server, monkeypatch):
    monkeypatch.setattr(settings, "FACTS_IN_PROMPT", 2)
    brain = _brain(tmp_path, llm)
    facts = ["Mon chat s'appelle Tom", "J'ai une voiture rouge", "Je joue de la guitare",
             "Mon anniversaire est le 3 mai", "Ma box internet est une Livebox"]
    for fact in facts:
        brain.long_term.add_fact(fact)

    brain.process("Mon wifi ne marche plus, que faire ?")
    system = server.requests[0]["messages"][0]["content"]
    assert "Ma box internet est une Livebox" in system
    assert sum(fact in system for fact in facts) == 2


def test_brain_without_embed_model_works_as_before(tmp_path):
    with FakeOllama() as server:  # pas de bge-m3
        llm = Ollama(host=server.url, model="mistral")
        brain = _brain(tmp_path, llm)
        brain.tasks.add_note("1234", title="Code wifi")
        for i in range(15):
            brain.long_term.add_fact(f"fait numéro {i}")
        server.replies.append({"content": "D'accord."})
        assert brain.process("mot de passe de la box ?") == "D'accord."
        system = server.requests[0]["messages"][0]["content"]
        assert "Notes de l'utilisateur" not in system
        assert all(f"fait numéro {i}" in system for i in range(15))
        assert "ollama pull bge-m3" in brain.semantic_health()


def test_brain_skips_embeddings_when_not_needed(tmp_path, llm, server):
    brain = _brain(tmp_path, llm)
    brain.long_term.add_fact("J'aime le thé")
    brain.process("Bonjour")
    assert server.embed_requests == []
    assert brain.semantic_health() is None


def test_chercher_notes_by_meaning(tmp_path, llm, server):
    store = TaskStore(tmp_path / "m.db")
    store.add_note("1234-ABCD", title="Code wifi")
    store.add_note("Acheter du lait")
    memory = SemanticMemory(tmp_path / "m.db", llm, model="bge-m3", enabled=True)
    long_term = LongTermMemory(db_path=tmp_path / "m.db")

    tools = build_tools(long_term, store, _env(tmp_path), role="user", semantic=memory)
    found = tools.execute("chercher_notes", {"recherche": "mot de passe de la box"})
    assert "Code wifi — 1234-ABCD" in found and "lait" not in found
    # Les mots trouvés d'abord, puis le sens
    assert "lait" in tools.execute("chercher_notes", {"recherche": "lait"})

    plain = build_tools(long_term, store, _env(tmp_path), role="user")
    assert plain.execute("chercher_notes", {"recherche": "mot de passe de la box"}) == (
        "Aucune note trouvée.")


# ─────────────────────────────────────────────
# Coût par message
# ─────────────────────────────────────────────

def test_prepare_skips_database_when_nothing_changed(tmp_path, llm, server, monkeypatch):
    memory = SemanticMemory(tmp_path / "m.db", llm, model="bge-m3", enabled=True)
    notes = {"1": "Code wifi : 1234"}
    memory.prepare({"note": notes}, "wifi ?")
    calls = []
    monkeypatch.setattr(memory.store, "prune", lambda *a: calls.append("prune"))
    monkeypatch.setattr(memory.store, "stale", lambda *a: calls.append("stale") or [])
    memory.prepare({"note": dict(notes)}, "et la box ?")
    assert calls == []
    # Une note change : la base est relue pour ce type seulement
    memory.prepare({"note": {"1": "Code wifi : 9999"}}, "wifi ?")
    assert calls == ["prune", "stale"]


def test_prepare_retries_sync_after_a_failure(tmp_path, server):
    llm = Ollama(host=server.url, model="mistral")
    memory = SemanticMemory(tmp_path / "m.db", llm, model="absent", enabled=True)
    assert memory.prepare({"note": {"1": "wifi"}}, "box") is None
    assert memory._synced == {}


def test_vector_store_keeps_one_connection(tmp_path):
    store = VectorStore(tmp_path / "v.db", use_extension=False)
    store.put("note", "m", [("1", "wifi", fake_embed("wifi"))])
    first = store._conn
    store.search("note", "m", fake_embed("box"))
    store.stale("note", {"1": "wifi"}, "m")
    assert store._conn is first
    store.close()
    assert store._conn is None
    assert store.stale("note", {"1": "wifi"}, "m") == []


@pytest.mark.parametrize("message, expected", [
    ("Bonjour", False), ("merci !", False), ("ok cool", False),
    ("Comment va le serveur ?", True), ("code du wifi stp", True),
])
def test_worth_searching(message, expected):
    assert semantic_module.worth_searching(message) is expected


def test_brain_skips_embeddings_for_short_messages(tmp_path, llm, server):
    brain = _brain(tmp_path, llm)
    brain.tasks.add_note("1234-ABCD", title="Code wifi")
    brain.process("Merci")
    assert server.embed_requests == []
    brain.process("Le code du wifi ?")
    assert len(server.embed_requests) == 1


@pytest.mark.parametrize("value, ram, expected", [
    ("auto", 7.6, "granite-embedding:278m"),
    ("auto", 16.0, "bge-m3"),
    ("", 11.6, "bge-m3"),
    ("auto", 0.0, "bge-m3"),          # RAM inconnue
    ("bge-m3:latest", 4.0, "bge-m3:latest"),
    ("nomic-embed-text", 32.0, "nomic-embed-text"),
])
def test_resolve_embed_model(value, ram, expected):
    assert settings.resolve_embed_model(value, ram=ram) == expected
