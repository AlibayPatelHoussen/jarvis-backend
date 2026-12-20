"""
core/semantic.py
================
Mémoire par le sens.

Chaque texte que Jarvis garde (un fait sur l'utilisateur, une note) devient
un vecteur : une liste de nombres qui représente son sens, calculée par un
modèle d'embeddings d'Ollama (bge-m3 par défaut). Les vecteurs sont rangés
dans une base vectorielle — SQLite avec l'extension sqlite-vec, dans le
fichier de mémoire de chaque utilisateur — comme une bibliothèque rangée par
sujet : deux textes qui parlent de la même chose ont des vecteurs proches,
même s'ils n'ont aucun mot en commun.

Une question est transformée de la même façon ; Jarvis prend alors les faits
et les notes les plus proches : « c'est quoi le mot de passe de la box ? »
retrouve la note « code wifi : 1234 ».

Batching : les textes à ranger et la question partent ensemble vers le modèle,
en un seul passage (par lots de JARVIS_EMBED_BATCH).

Sans modèle d'embeddings (pas installé, Ollama arrêté), tout continue comme
avant : tous les faits dans le prompt, recherche des notes par mots.
"""

import hashlib
import re
import threading
import logging
import math
import sqlite3
import time
from array import array
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from config import settings

logger = logging.getLogger("jarvis.semantic")

try:  # extension SQLite de recherche vectorielle (pip install sqlite-vec)
    import sqlite_vec
except ImportError:  # pragma: no cover - dépend de l'installation
    sqlite_vec = None

# Après un échec (modèle absent, Ollama arrêté), on réessaie au bout de :
RETRY_AFTER_S = 300
# Notes rangées dans la base vectorielle (les plus récentes)
MAX_NOTES = 500


def search_min_score() -> float:
    """Une recherche demandée (chercher_notes) accepte des notes un peu moins proches."""
    return max(0.0, settings.SEMANTIC_MIN_SCORE - 0.1)


def _pack(vector: list[float]) -> bytes:
    """Vecteur → BLOB float32 (le format que lit sqlite-vec)."""
    return array("f", vector).tobytes()


def _unpack(blob: bytes) -> array:
    vec = array("f")
    vec.frombytes(blob)
    return vec


def _cosine(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def _fingerprint(model: str, items: dict[str, str]) -> str:
    """Empreinte d'une collection de textes (change dès qu'un texte change)."""
    h = hashlib.sha256(model.encode("utf-8"))
    for ref in sorted(items):
        h.update(b"\0" + ref.encode("utf-8") + b"\1" + items[ref].encode("utf-8"))
    return h.hexdigest()


# Messages trop courts pour chercher par le sens ("bonjour", "merci", "ok")
MIN_QUERY_WORDS = 3


def worth_searching(message: str) -> bool:
    """True si le message a assez de mots pour une recherche par le sens."""
    return len(re.findall(r"\w+", message or "")) >= MIN_QUERY_WORDS


class VectorStore:
    """
    Base vectorielle dans SQLite : un vecteur par texte rangé, identifié par
    son type (« fact », « note ») et sa référence (clé du fait, id de la note).

    Avec sqlite-vec, la recherche des plus proches voisins se fait dans SQLite
    (vec_distance_cosine) ; sans l'extension, le même calcul en Python.
    """

    def __init__(self, db_path: Path, use_extension: bool = True):
        self.db_path = Path(db_path)
        self.use_extension = use_extension and sqlite_vec is not None
        # Une seule connexion (sqlite-vec chargé une fois), partagée entre
        # les fils de l'API sous un verrou
        self._conn: Optional[sqlite3.Connection] = None
        self._lock = threading.RLock()
        self._init_db()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        if self.use_extension:
            try:
                conn.enable_load_extension(True)
                sqlite_vec.load(conn)
                conn.enable_load_extension(False)
            except (AttributeError, sqlite3.Error) as e:
                # Python compilé sans chargement d'extensions : calcul en Python
                logger.warning("sqlite-vec indisponible (%s) : recherche en Python", e)
                self.use_extension = False
        return conn

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._conn is None:
                self._conn = self._open()
            try:
                with self._conn:
                    yield self._conn
            except sqlite3.DatabaseError:
                # Connexion abîmée (fichier remplacé…) : rouverte au prochain appel
                self.close()
                raise

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    @property
    def backend(self) -> str:
        return "sqlite-vec" if self.use_extension else "python"

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS vectors (
                    kind      TEXT NOT NULL,
                    ref       TEXT NOT NULL,
                    model     TEXT NOT NULL,
                    text_hash TEXT NOT NULL,
                    dim       INTEGER NOT NULL,
                    vector    BLOB NOT NULL,
                    PRIMARY KEY (kind, ref)
                )
            """)

    def stale(self, kind: str, items: dict[str, str], model: str) -> list[str]:
        """Références à (re)calculer : nouvelles, texte modifié ou autre modèle."""
        with self._connect() as conn:
            known = {
                ref: (m, h) for ref, m, h in conn.execute(
                    "SELECT ref, model, text_hash FROM vectors WHERE kind = ?", (kind,))
            }
        return [ref for ref, text in items.items() if known.get(ref) != (model, _hash(text))]

    def put(self, kind: str, model: str, rows: list[tuple[str, str, list[float]]]) -> None:
        """Range des vecteurs : [(ref, texte, vecteur)]."""
        with self._connect() as conn:
            conn.executemany("""
                INSERT INTO vectors (kind, ref, model, text_hash, dim, vector)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(kind, ref) DO UPDATE SET
                    model = excluded.model, text_hash = excluded.text_hash,
                    dim = excluded.dim, vector = excluded.vector
            """, [(kind, ref, model, _hash(text), len(vec), _pack(vec)) for ref, text, vec in rows])

    def prune(self, kind: str, keep: set[str]) -> int:
        """Retire les vecteurs des textes qui n'existent plus (fait oublié, note supprimée)."""
        with self._connect() as conn:
            refs = [r for (r,) in conn.execute("SELECT ref FROM vectors WHERE kind = ?", (kind,))]
            gone = [(kind, r) for r in refs if r not in keep]
            conn.executemany("DELETE FROM vectors WHERE kind = ? AND ref = ?", gone)
            return len(gone)

    def search(self, kind: str, model: str, query: list[float], k: int = 5,
               min_score: float = 0.0) -> list[tuple[str, float]]:
        """Les k textes les plus proches de la question : [(ref, ressemblance 0 à 1)]."""
        params = (kind, model, len(query))
        with self._connect() as conn:
            if self.use_extension:
                rows = conn.execute("""
                    SELECT ref, 1 - vec_distance_cosine(vector, ?) AS score
                    FROM vectors WHERE kind = ? AND model = ? AND dim = ?
                    ORDER BY score DESC LIMIT ?
                """, (_pack(query),) + params + (k,)).fetchall()
            else:
                rows = [
                    (ref, _cosine(query, _unpack(blob))) for ref, blob in conn.execute(
                        "SELECT ref, vector FROM vectors WHERE kind = ? AND model = ? AND dim = ?",
                        params)
                ]
                rows = sorted(rows, key=lambda r: r[1], reverse=True)[:k]
        return [(ref, float(score)) for ref, score in rows if score >= min_score]


class SemanticMemory:
    """
    Embeddings (Ollama) + base vectorielle (VectorStore) pour un utilisateur.

    Usage :
        semantic = SemanticMemory(db_path, ollama)
        query = semantic.prepare({"fact": faits, "note": notes}, message)
        if query:  # None = mémoire par le sens indisponible
            semantic.search("note", query, k=3, min_score=0.55)
    """

    def __init__(self, db_path: Path, llm, model: str = None, enabled: bool = None,
                 batch: int = None, store: VectorStore = None):
        self.llm = llm
        self.model = model or settings.OLLAMA_EMBED_MODEL
        self.enabled = settings.SEMANTIC_ENABLED if enabled is None else enabled
        self.batch = batch or settings.EMBED_BATCH
        self.store = store or VectorStore(db_path)
        self._down_until = 0.0
        self.last_error: Optional[str] = None
        # Empreinte des textes déjà rangés, par type : rien à relire en base
        # tant que les faits / notes ne changent pas
        self._synced: dict[str, str] = {}

    def ready(self) -> bool:
        """False si désactivée, ou en pause après un échec récent."""
        return self.enabled and hasattr(self.llm, "embed") and time.monotonic() >= self._down_until

    def _embed(self, texts: list[str]) -> Optional[list[list[float]]]:
        """Les textes par lots, chaque lot en un seul passage du modèle."""
        vectors: list[list[float]] = []
        try:
            for i in range(0, len(texts), self.batch):
                vectors += self.llm.embed(texts[i:i + self.batch], model=self.model)
        except Exception as e:  # modèle absent, Ollama arrêté… : on continue sans
            if self.last_error != str(e):
                logger.warning("Mémoire par le sens en pause : %s", e)
            self.last_error = str(e)
            self._down_until = time.monotonic() + RETRY_AFTER_S
            return None
        self.last_error = None
        return vectors

    def prepare(self, collections: dict[str, dict[str, str]], query: str) -> Optional[list[float]]:
        """
        Range ce qui manque dans la base vectorielle (textes nouveaux ou
        modifiés, en retirant ceux qui n'existent plus) et calcule le vecteur
        de la question : le tout dans le même passage du modèle.

        Args:
            collections : {"fact": {clé: texte}, "note": {id: texte}, ...}
            query       : La question de l'utilisateur

        Returns:
            Le vecteur de la question, ou None si indisponible
        """
        if not self.ready():
            return None
        pending: list[tuple[str, str, str]] = []  # (kind, ref, texte)
        changed: dict[str, str] = {}
        for kind, items in collections.items():
            mark = _fingerprint(self.model, items)
            if self._synced.get(kind) == mark:
                continue  # rien n'a changé depuis le dernier message
            changed[kind] = mark
            self.store.prune(kind, set(items))
            stale = self.store.stale(kind, items, self.model)
            pending += [(kind, ref, items[ref]) for ref in stale]
        vectors = self._embed([query] + [text for _, _, text in pending])
        if vectors is None:
            return None
        by_kind: dict[str, list[tuple[str, str, list[float]]]] = {}
        for (kind, ref, text), vec in zip(pending, vectors[1:]):
            by_kind.setdefault(kind, []).append((ref, text, vec))
        for kind, rows in by_kind.items():
            self.store.put(kind, self.model, rows)
        self._synced.update(changed)
        return vectors[0]

    def search(self, kind: str, query: list[float], k: int = 5,
               min_score: float = 0.0) -> list[tuple[str, float]]:
        return self.store.search(kind, self.model, query, k=k, min_score=min_score)

    def find(self, kind: str, items: dict[str, str], query: str, k: int = 5,
             min_score: float = 0.0) -> Optional[list[tuple[str, float]]]:
        """prepare + search pour un seul type de textes (None = indisponible)."""
        vec = self.prepare({kind: items}, query)
        return None if vec is None else self.search(kind, vec, k=k, min_score=min_score)


def note_text(note: dict) -> str:
    """Le texte d'une note tel qu'il est rangé (titre + contenu)."""
    title = (note.get("title") or "").strip()
    return f"{title} : {note['content']}" if title else note["content"]
