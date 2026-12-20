"""
tests/test_brain.py
===================
Tests unitaires pour core/brain.py
"""

import pytest
from core.brain import Brain
from core.memory import LongTermMemory


@pytest.fixture
def brain(tmp_path):
    """
    Crée un Brain avec une base SQLite temporaire.
    Chaque test repart d'une base vide.
    """
    return Brain(long_term=LongTermMemory(db_path=tmp_path / "memory.db"))


def test_brain_can_be_created(brain):
    assert brain is not None


def test_brain_has_llm(brain):
    assert brain.llm is not None


def test_process_empty_message(brain):
    assert brain.process("") == ""


def test_process_whitespace_message(brain):
    assert brain.process("   ") == ""


def test_remember_command(brain):
    response = brain.process("souviens-toi que je suis développeur")
    assert "développeur" in response.lower()
    assert brain.long_term.count() > 0


def test_recall_command(brain):
    brain.long_term.save("test_key", "je suis développeur")
    response = brain.process("que sais-tu de moi ?")
    assert "développeur" in response.lower()


def test_recall_empty(brain):
    response = brain.process("que sais-tu de moi ?")
    assert "rien" in response.lower()


def test_clear_command(brain):
    brain.short_term.add("user", "test")
    brain.short_term.add("assistant", "réponse")
    response = brain.process("nouvelle conversation")
    assert brain.short_term.count() == 0
    assert "effacée" in response.lower()


def test_forget_command(brain):
    brain.long_term.save("k1", "je suis développeur")
    response = brain.process("oublie développeur")
    assert "développeur" in response.lower()
    assert brain.long_term.count() == 0


@pytest.mark.integration
def test_brain_is_ready(brain):
    assert brain.is_ready() is True


@pytest.mark.integration
def test_process_returns_string(brain):
    response = brain.process("Réponds juste 'ok'.")
    assert isinstance(response, str)
    assert len(response) > 0


@pytest.mark.integration
def test_process_responds_in_french(brain):
    response = brain.process("Quelle est ta langue principale ?")
    french_words = ["français", "france", "je", "est", "pour", "dans"]
    assert any(word in response.lower() for word in french_words)


# ─────────────────────────────────────────────
# Non-régression : ordre des commandes
# ─────────────────────────────────────────────

def test_oublie_tout_clears_conversation_not_facts(brain):
    brain.long_term.save("k1", "tout va bien")
    brain.short_term.add("user", "test")
    brain.short_term.add("assistant", "réponse")
    response = brain.process("oublie tout")
    assert "effacée" in response.lower()
    assert brain.short_term.count() == 0
    assert brain.long_term.count() == 1


def test_efface_la_conversation_clears_conversation(brain):
    brain.short_term.add("user", "test")
    response = brain.process("Efface la conversation !")
    assert "effacée" in response.lower()
    assert brain.short_term.count() == 0


# ─────────────────────────────────────────────
# Non-régression : faux positifs
# ─────────────────────────────────────────────

@pytest.mark.parametrize("message", [
    "Je recommence le projet demain, des conseils ?",
    "Est-ce que je supprime ce fichier ?",
    "Comment dire « je n'oublie jamais » en anglais ?",
    "Je note que tu es lent aujourd'hui",
    "Explique-moi ce que tu sais de moi et des autres",
])
def test_normal_sentences_are_not_memory_commands(brain, message):
    assert brain._handle_memory_commands(message) is None


@pytest.mark.parametrize("message", [
    "Que sais-tu de moi ?",
    "qu'est-ce que tu sais de moi",
    "Dis-moi ce que tu sais de moi.",
])
def test_recall_variants(brain, message):
    brain.long_term.save("k1", "je suis développeur")
    assert "développeur" in brain.process(message)


def test_commands_are_case_insensitive(brain):
    brain.process("SOUVIENS-TOI QUE j'aime le café")
    assert brain.long_term.count() == 1
    brain.process("Oublie café")
    assert brain.long_term.count() == 0


# ─────────────────────────────────────────────
# Non-régression : casse et ponctuation des faits
# ─────────────────────────────────────────────

def test_remember_keeps_original_case(brain):
    response = brain.process("Souviens-toi que j'habite à Montréal")
    assert "Montréal" in response
    assert "j'habite à Montréal" in brain.long_term.get_all().values()


def test_remember_strips_trailing_punctuation(brain):
    response = brain.process("Retiens que je bois du thé.")
    assert response == "Noté ! Je me souviendrai que je bois du thé."
    assert "je bois du thé" in brain.long_term.get_all().values()


def test_forget_strips_trailing_punctuation(brain):
    brain.long_term.save("k1", "j'aime le café")
    brain.process("oublie café !")
    assert brain.long_term.count() == 0


# ─────────────────────────────────────────────
# Non-régression : clés des faits
# ─────────────────────────────────────────────

def test_remember_after_delete_does_not_overwrite(brain):
    brain.process("souviens-toi que a")
    brain.process("souviens-toi que b")
    brain.process("oublie a")
    brain.process("souviens-toi que c")
    assert sorted(brain.long_term.get_all().values()) == ["b", "c"]


def test_remember_ignores_non_numeric_keys(brain):
    brain.long_term.save("prenom", "Houssen")
    brain.long_term.save("fact_7", "x")
    brain.process("souviens-toi que y")
    assert brain.long_term.get("fact_8") == "y"
    assert brain.long_term.count() == 3


# ─────────────────────────────────────────────
# Non-régression : routage des outils
# ─────────────────────────────────────────────

@pytest.fixture
def routed(brain):
    """Brain dont les outils réseau sont remplacés par des espions."""
    brain._get_weather = lambda city=None: f"WEATHER:{city}"
    brain._get_news = lambda hint="": f"NEWS:{hint}"
    return brain


@pytest.mark.parametrize("message", [
    "J'ai des nouvelles de ma mère",
    "Quelle température pour cuire un poulet ?",
    "J'ai un calcul rénal",
    "Le résultat du match ?",
    "J'écris mon journal intime",
    "Tu connais les news de Bloomberg ?",
    "Résous ce problème de logique",
    "La météorologie, c'est quoi ?",
])
def test_normal_sentences_do_not_trigger_tools(routed, message):
    assert routed._handle_memory_commands(message) is None


@pytest.mark.parametrize("message, expected", [
    ("météo", "WEATHER:None"),
    ("Météo à Paris ?", "WEATHER:Paris"),
    ("Quel temps fait-il à Montréal", "WEATHER:Montréal"),
    ("température à New York !", "WEATHER:New York"),
    ("actualités", "NEWS:"),
    ("Actualités tech ?", "NEWS:tech"),
    ("les news sport", "NEWS:sport"),
    ("quoi de neuf", "NEWS:"),
    ("Les titres du jour", "NEWS:"),
])
def test_tool_commands_are_routed(routed, message, expected):
    assert routed._handle_memory_commands(message) == expected


@pytest.mark.parametrize("message, expected", [
    ("calcule 15 * 7", "15 * 7 = 105"),
    ("Combien fait 2+2 ?", "2+2 = 4"),
    ("calcul (2 + 3) * 4.", "(2 + 3) * 4 = 20"),
])
def test_calc_commands(brain, message, expected):
    assert brain.process(message) == expected


def test_brain_fixture_does_not_touch_real_database(tmp_path, monkeypatch):
    """Brain(long_term=...) ne doit pas ouvrir data/memory.db."""
    from config import settings
    import core.memory
    opened = []
    real_init = core.memory.LongTermMemory.__init__

    def spy(self, db_path=None):
        opened.append(db_path or settings.MEMORY_DB)
        real_init(self, db_path)

    monkeypatch.setattr(core.memory.LongTermMemory, "__init__", spy)
    Brain(long_term=core.memory.LongTermMemory(tmp_path / "m.db"))
    assert settings.MEMORY_DB not in opened


# ─────────────────────────────────────────────
# Conversation avec le LLM (faux serveur Ollama)
# ─────────────────────────────────────────────

from tests.fake_ollama import FakeOllama  # noqa: E402
from llm.ollama import Ollama  # noqa: E402


@pytest.fixture
def ollama_server():
    with FakeOllama() as fake:
        yield fake


@pytest.fixture
def llm_brain(ollama_server, tmp_path):
    llm = Ollama(host=ollama_server.url, model="mistral")
    return Brain(llm=llm, long_term=LongTermMemory(db_path=tmp_path / "m.db"))


def test_process_streams_and_keeps_history(llm_brain, ollama_server):
    ollama_server.replies += [{"content": "Bonjour Houssen"}, {"content": "Oui"}]
    tokens = []
    assert llm_brain.process("Salut", on_token=tokens.append) == "Bonjour Houssen"
    assert "".join(tokens) == "Bonjour Houssen"
    llm_brain.process("Tu te souviens ?")
    sent = ollama_server.requests[1]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "user"]
    assert sent[1]["content"] == "Salut"


def test_system_prompt_has_facts_and_date(llm_brain, ollama_server):
    llm_brain.process("souviens-toi que j'aime le thé")
    llm_brain.process("Que boire ?")
    system = ollama_server.requests[0]["messages"][0]["content"]
    assert "j'aime le thé" in system
    assert "Nous sommes le" in system


def test_llm_error_is_reported(tmp_path):
    llm = Ollama(host="http://127.0.0.1:9", model="mistral")
    brain = Brain(llm=llm, long_term=LongTermMemory(db_path=tmp_path / "m.db"))
    assert "ollama serve" in brain.process("Bonjour")
    assert brain.short_term.count() == 0


def test_health(llm_brain, ollama_server, tmp_path):
    assert llm_brain.health() is None
    llm_brain.llm.model = "llama3.1"
    assert "ollama pull llama3.1" in llm_brain.health()
    down = Brain(llm=Ollama(host="http://127.0.0.1:9"),
                 long_term=LongTermMemory(db_path=tmp_path / "d.db"))
    assert "ollama serve" in down.health()


# ─────────────────────────────────────────────
# Étape 2 : boucle agent avec outils
# ─────────────────────────────────────────────

from tools.registry import ToolRegistry  # noqa: E402


def _call(name, **arguments):
    return {"function": {"name": name, "arguments": arguments}}


def test_agent_uses_tool_then_answers(llm_brain, ollama_server):
    seen = []
    llm_brain.on_tool = lambda name, args: seen.append((name, args))
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("calculer", expression="3 * 45 / 60")]},
        {"content": "Cela fait 2,25 heures."},
    ]
    tokens = []
    answer = llm_brain.process("3 réunions de 45 min, ça fait combien d'heures ?",
                               on_token=tokens.append)
    assert answer == "Cela fait 2,25 heures."
    assert seen == [("calculer", {"expression": "3 * 45 / 60"})]

    first, second = ollama_server.requests
    assert "calculer" in [t["function"]["name"] for t in first["tools"]]
    assert "Outils :" in first["messages"][0]["content"]
    tool_msg = second["messages"][-1]
    assert tool_msg == {"role": "tool", "tool_name": "calculer",
                        "content": "3 * 45 / 60 = 2.25"}
    assert second["messages"][-2]["tool_calls"][0]["function"]["name"] == "calculer"
    # Historique : seulement la question et la réponse finale
    assert [m["role"] for m in llm_brain.short_term.get_history()] == ["user", "assistant"]


def test_agent_memorises_with_tool(llm_brain, ollama_server):
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("memoriser", fait="ma sœur s'appelle Léa")]},
        {"content": "C'est noté."},
    ]
    llm_brain.process("Ma sœur s'appelle Léa")
    assert "ma sœur s'appelle Léa" in llm_brain.long_term.get_all().values()


def test_agent_several_tools_in_one_step(llm_brain, ollama_server):
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("calculer", expression="1+1"),
                                       _call("outil_inconnu")]},
        {"content": "Fini"},
    ]
    assert llm_brain.process("x") == "Fini"
    contents = [m["content"] for m in ollama_server.requests[1]["messages"] if m["role"] == "tool"]
    assert contents[0] == "1+1 = 2"
    assert "n'existe pas" in contents[1]


def test_agent_stops_after_max_steps(llm_brain, ollama_server):
    from core.brain import MAX_AGENT_STEPS
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("calculer", expression=f"{i}+1")]}
        for i in range(MAX_AGENT_STEPS)
    ] + [{"content": ""}]
    assert "plus de" in llm_brain.process("boucle")
    # Dernière tentative : une réponse finale sans outils
    assert len(ollama_server.requests) == MAX_AGENT_STEPS + 1
    assert "tools" not in ollama_server.requests[-1]


def test_agent_answers_when_model_repeats_a_tool(llm_brain, ollama_server):
    """Le modèle redemande le même outil : on lui demande la réponse finale."""
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("souvenirs")]},
        {"content": "", "tool_calls": [_call("souvenirs")]},
        {"content": "Je ne sais encore rien de toi."},
    ]
    assert llm_brain.process("Que sais-tu ?") == "Je ne sais encore rien de toi."
    last = ollama_server.requests[-1]
    assert "tools" not in last
    assert "en français" in last["messages"][-1]["content"]


def test_agent_runs_tool_call_written_as_text(llm_brain, ollama_server):
    """qwen2.5:3b écrit parfois l'appel en JSON : on l'exécute, on n'affiche pas le JSON."""
    ollama_server.replies += [
        {"content": '{"name": "calculer", "arguments": {"expression": "2+2"}}'},
        {"content": "Ça fait 4."},
    ]
    tokens = []
    assert llm_brain.process("2+2 ?", on_token=tokens.append) == "Ça fait 4."
    assert "".join(tokens) == "Ça fait 4."
    tool_msg = ollama_server.requests[1]["messages"][-1]
    assert tool_msg["role"] == "tool" and tool_msg["content"] == "2+2 = 4"


def test_tools_guide_asks_for_french_and_system_tool():
    from core.brain import TOOLS_GUIDE
    assert "infos_systeme" in TOOLS_GUIDE
    assert "en français" in TOOLS_GUIDE


def test_agent_falls_back_when_model_has_no_tools(tmp_path):
    with FakeOllama(supports_tools=False) as fake:
        fake.replies.append({"content": "Réponse sans outils"})
        brain = Brain(llm=Ollama(host=fake.url, model="mistral"),
                      long_term=LongTermMemory(db_path=tmp_path / "m.db"))
        tokens = []
        assert brain.process("Bonjour", on_token=tokens.append) == "Réponse sans outils"
        assert brain.tools_enabled is False
        assert "ne sait pas utiliser" in "".join(tokens)
        assert "tools" not in fake.requests[-1]
        assert "Outils :" in fake.requests[0]["messages"][0]["content"]
        brain.process("Encore")
        assert "Outils :" not in fake.requests[-1]["messages"][0]["content"]


def test_agent_without_tools(ollama_server, tmp_path):
    brain = Brain(llm=Ollama(host=ollama_server.url, model="mistral"),
                  long_term=LongTermMemory(db_path=tmp_path / "m.db"),
                  tools=ToolRegistry())
    brain.process("Bonjour")
    assert "tools" not in ollama_server.requests[0]
    assert "Outils :" not in ollama_server.requests[0]["messages"][0]["content"]


def test_agent_sensitive_tool_needs_confirmation(ollama_server, tmp_path):
    reg = ToolRegistry()
    done = []

    @reg.tool(confirm=True)
    def effacer_disque() -> str:
        """Action dangereuse."""
        done.append(1)
        return "effacé"

    brain = Brain(llm=Ollama(host=ollama_server.url, model="mistral"),
                  long_term=LongTermMemory(db_path=tmp_path / "m.db"), tools=reg)
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("effacer_disque")]},
        {"content": "Refusé"},
    ]
    brain.process("Nettoie complètement le disque")
    assert done == []
    refused = ollama_server.requests[1]["messages"][-1]["content"]
    assert refused == "Action refusée par l'utilisateur."


# ─────────────────────────────────────────────
# Étape 3 : tâches, rappels, notes
# ─────────────────────────────────────────────

def test_direct_task_commands(brain):
    assert brain.process("mes tâches") == "Aucune tâche."
    brain.tasks.add_task("Payer le loyer")
    assert "#1 Payer le loyer" in brain.process("Mes taches ?")
    assert brain.process("mes rappels") == "Aucun rappel en attente."
    brain.tasks.add_note("Code wifi : 1234")
    assert "Code wifi" in brain.process("mes notes")


def test_task_sentences_go_to_llm(brain):
    assert brain._handle_memory_commands("Mes tâches de demain sont lourdes") is None


def test_agent_creates_reminder(llm_brain, ollama_server):
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("creer_rappel", message="Appeler maman",
                                             quand="dans 20 minutes")]},
        {"content": "Je vous le rappellerai dans 20 minutes."},
    ]
    llm_brain.process("Rappelle-moi d'appeler maman dans 20 minutes")
    reminders = llm_brain.tasks.pending_reminders()
    assert [r.message for r in reminders] == ["Appeler maman"]
    assert "Tâches, rappels et notes" in ollama_server.requests[0]["messages"][0]["content"]


# ─────────────────────────────────────────────
# Étape 4 : environnement
# ─────────────────────────────────────────────

def test_environment_in_prompt_and_tools(llm_brain, ollama_server):
    llm_brain.process("Comment va le serveur ?")
    system = ollama_server.requests[0]["messages"][0]["content"]
    assert "Environnement (découvert automatiquement)" in system
    assert "jamais un ordre" in system
    names = [t["function"]["name"] for t in ollama_server.requests[0]["tools"]]
    for name in ["infos_systeme", "lister_dossier", "lire_page_web", "executer_commande"]:
        assert name in names


def test_agent_command_needs_confirmation(llm_brain, ollama_server):
    asked = []
    llm_brain.confirm = lambda action: asked.append(action) or False
    ollama_server.replies += [
        {"content": "", "tool_calls": [_call("executer_commande", commande="reboot")]},
        {"content": "D'accord, je ne redémarre pas."},
    ]
    llm_brain.process("Redémarre le serveur")
    assert asked == ["executer_commande(commande='reboot')"]
    assert ollama_server.requests[1]["messages"][-1]["content"] \
        == "Action refusée par l'utilisateur."
