"""Stockage SQLite des éléments, messages, validations et événements d'audit.

Hypothèses : accès concurrents locaux (pas de système de fichiers réseau),
écritures courtes et rares. Le journal SQLite reste en mode ``DELETE`` : une
base ``WAL`` ne peut pas être ouverte depuis un répertoire en lecture seule,
cas d'une sandbox d'agent.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 1
BUSY_TIMEOUT_S = 10.0  # attente d'un verrou détenu par une autre session
MAX_REVIEW_ROUNDS = 6  # au-delà, l'arbitrage revient à l'utilisateur ; une boucle y revient plus tôt (AGENTS.md)
MAX_TITLE = 160  # caractères ; garde les synthèses courtes pour les agents
MAX_BODY = 4000  # caractères ; un message renvoie vers les fichiers
USER = "user"

KINDS = ("task", "deferred", "review", "decision", "handoff")
STATUSES = ("open", "in_progress", "blocked", "changes_requested", "done",
            "abandoned", "recorded")
ACTIVE = ("open", "in_progress", "blocked", "changes_requested")
CATEGORIES = ("code", "doc", "tests", "other")
OUTCOMES = ("accepted", "edited", "rejected")  # utile, utile corrigé, à refaire
RUN_STATUSES = ("ok", "invalid", "error", "deferred", "remote", "resumed")
LOCAL = "local"  # préfixe des acteurs exécutés par le moteur local
# Moteurs dont la production est rendue à l'assistant puis notée (issue).
DELEGATES = (LOCAL, "codex")
MESSAGE_TYPES = ("request", "result", "blocker", "info")

_DDL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE items(
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, category TEXT NOT NULL,
  title TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL,
  blocking INTEGER NOT NULL, author TEXT NOT NULL, assignee TEXT NOT NULL,
  parent INTEGER REFERENCES items(id), branch TEXT NOT NULL,
  paths TEXT NOT NULL, hashes TEXT NOT NULL, acceptance TEXT NOT NULL,
  evidence TEXT NOT NULL, rounds INTEGER NOT NULL,
  created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE INDEX items_status ON items(status, kind);
CREATE TABLE messages(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, sender TEXT NOT NULL,
  recipient TEXT NOT NULL, type TEXT NOT NULL, item INTEGER REFERENCES items(id),
  body TEXT NOT NULL, acked TEXT NOT NULL);
CREATE TABLE validations(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL,
  name TEXT NOT NULL, fingerprint TEXT NOT NULL, exit_code INTEGER NOT NULL,
  seconds REAL NOT NULL, summary TEXT NOT NULL);
CREATE INDEX validations_key ON validations(name, fingerprint);
CREATE TABLE events(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL,
  client TEXT NOT NULL, action TEXT NOT NULL, item INTEGER, detail TEXT NOT NULL);
CREATE TABLE runs(
  id INTEGER PRIMARY KEY, ts TEXT NOT NULL, actor TEXT NOT NULL, client TEXT NOT NULL,
  item INTEGER REFERENCES items(id), task TEXT NOT NULL, role TEXT NOT NULL,
  engine TEXT NOT NULL, model TEXT NOT NULL, policy TEXT NOT NULL, status TEXT NOT NULL,
  reason TEXT NOT NULL, request TEXT NOT NULL, files TEXT NOT NULL,
  attempts INTEGER NOT NULL, prompt_tokens INTEGER, output_tokens INTEGER,
  prompt_tps REAL, output_tps REAL, wait_s REAL NOT NULL, seconds REAL NOT NULL,
  returned_chars INTEGER NOT NULL, outcome TEXT NOT NULL, outcome_by TEXT NOT NULL,
  outcome_note TEXT NOT NULL);
CREATE INDEX runs_task ON runs(task, model, policy);
CREATE TRIGGER events_no_update BEFORE UPDATE ON events
  BEGIN SELECT RAISE(ABORT, 'journal en ajout seul'); END;
CREATE TRIGGER events_no_delete BEFORE DELETE ON events
  BEGIN SELECT RAISE(ABORT, 'journal en ajout seul'); END;
"""


class BoardError(Exception):
    """Opération refusée par une règle du tableau ; le message est destiné à l'appelant."""


def now() -> str:
    """Retourne l'instant UTC en ISO 8601, à la seconde."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def data_dir(project: str) -> Path:
    """Retourne le répertoire de données du projet, hors dépôt Git.

    Parameters
    ----------
    project : str
        Nom du projet, utilisé comme nom de sous-répertoire.

    Returns
    -------
    pathlib.Path
        ``$AGENT_BOARD_DIR`` s'il est défini, sinon
        ``$XDG_DATA_HOME/agent-board/<project>`` (défaut ``~/.local/share``).
    """
    override = os.environ.get("AGENT_BOARD_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_DATA_HOME", "")
    # La spécification XDG impose d'ignorer une valeur relative.
    base = Path(xdg) if os.path.isabs(xdg) else Path.home() / ".local/share"
    return base / "agent-board" / project


class Board:
    """Accès transactionnel au tableau d'un projet.

    Parameters
    ----------
    directory : pathlib.Path
        Répertoire de la base ``board.db``, créé si nécessaire (mode 0700).
    actor : str
        Identité déclarée, par exemple ``claude/doc-reviewer`` ou ``user``.
    client : str
        Canal technique (``cli`` ou nom annoncé par le client MCP).
    branch : str
        Branche Git enregistrée avec les nouveaux éléments.

    Raises
    ------
    BoardError
        Base inaccessible, schéma inconnu ou identité vide.

    Examples
    --------
    >>> board = Board(Path("/tmp/demo"), actor="user")  # doctest: +SKIP
    >>> board.add("task", "Comparer deux seuils")  # doctest: +SKIP
    1
    """

    def __init__(self, directory: Path, actor: str, client: str = "cli",
                 branch: str = "") -> None:
        if not actor.strip():
            raise BoardError("acteur vide")
        self.path = directory / "board.db"
        self.actor, self.client, self.branch = actor.strip(), client, branch
        self.read_only = False
        if self.path.exists():
            # os.access tient compte des montages en lecture seule (sandbox).
            self.read_only = not (os.access(self.path, os.W_OK)
                                  and os.access(directory, os.W_OK))
        try:
            if not self.read_only:
                directory.mkdir(parents=True, exist_ok=True, mode=0o700)
                self._create()
        except (OSError, sqlite3.OperationalError) as error:
            raise BoardError(f"base inaccessible : {self.path} ({error})") from error
        with self._connect() as db:
            row = db.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        if row is None or int(row["value"]) != SCHEMA_VERSION:
            raise BoardError(f"schéma non pris en charge dans {self.path}")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Ouvre une connexion courte, en lecture seule si la base l'est."""
        mode = "ro" if self.read_only else "rwc"
        db = sqlite3.connect(f"file:{self.path}?mode={mode}", uri=True,
                             timeout=BUSY_TIMEOUT_S, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """Exécute un bloc dans une transaction exclusive, annulée sur erreur."""
        if self.read_only:
            raise BoardError(f"base en lecture seule : {self.path}")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    def _create(self) -> None:
        """Crée le schéma une seule fois, y compris entre processus concurrents."""
        # La table runs est un ajout compatible : une version antérieure l'ignore.
        exists = "SELECT 1 FROM sqlite_master WHERE name='runs'"
        with self._connect() as db:
            if db.execute(exists).fetchone():
                return
        with self._write() as db:
            if db.execute(exists).fetchone():  # créé entre-temps
                return
            # executescript() validerait la transaction : exécuter chaque ordre.
            buffer = ""
            known = {r["name"] for r in db.execute("SELECT name FROM sqlite_master")}
            for line in _DDL.splitlines():
                buffer += line + "\n"
                if sqlite3.complete_statement(buffer):
                    if buffer.split("(")[0].split()[2] not in known:
                        db.execute(buffer)
                    buffer = ""
            db.execute("INSERT OR IGNORE INTO meta VALUES('schema', ?)", (str(SCHEMA_VERSION),))
        os.chmod(self.path, 0o600)

    def _event(self, db: sqlite3.Connection, action: str, item: int | None,
               detail: Mapping[str, object]) -> None:
        """Ajoute un événement d'audit dans la transaction courante."""
        db.execute(
            "INSERT INTO events(ts,actor,client,action,item,detail) VALUES(?,?,?,?,?,?)",
            (now(), self.actor, self.client, action, item,
             json.dumps(detail, ensure_ascii=False)))

    @staticmethod
    def _get(db: sqlite3.Connection, item: int) -> sqlite3.Row:
        """Retourne un élément ou lève ``BoardError``."""
        row = db.execute("SELECT * FROM items WHERE id=?", (item,)).fetchone()
        if row is None:
            raise BoardError(f"élément #{item} inconnu")
        return row

    @staticmethod
    def _text(value: str, limit: int, name: str, required: bool = False) -> str:
        """Valide un texte : présence si requise et longueur maximale."""
        value = value.strip()
        if required and not value:
            raise BoardError(f"{name} obligatoire")
        if len(value) > limit:
            raise BoardError(f"{name} trop long ({len(value)} > {limit} caractères)")
        return value

    @staticmethod
    def _choice(value: str, allowed: Sequence[str], name: str) -> str:
        """Valide une valeur énumérée."""
        if value not in allowed:
            raise BoardError(f"{name} invalide : {value!r} ; attendu {', '.join(allowed)}")
        return value

    @staticmethod
    def _paths(paths: Sequence[str]) -> None:
        """Refuse les chemins vides, absolus ou remontants."""
        if any(not p or p.startswith("/") or ".." in Path(p).parts for p in paths):
            raise BoardError("les chemins doivent être relatifs à la racine du dépôt")

    @staticmethod
    def _arbitration(row: sqlite3.Row) -> bool:
        """Indique une relecture bloquée après trop de cycles de correction."""
        return (row["kind"] == "review" and row["status"] == "blocked"
                and row["rounds"] >= MAX_REVIEW_ROUNDS)

    def add(self, kind: str, title: str, *, body: str = "", category: str = "other",
            paths: Sequence[str] = (), assignee: str = "", acceptance: str = "",
            parent: int | None = None, blocking: bool = False,
            hashes: Mapping[str, str] | None = None) -> int:
        """Crée un élément et retourne son identifiant.

        Parameters
        ----------
        kind : str
            Une valeur de ``KINDS``.
        title, body : str
            Résumé et précisions ; longueurs bornées.
        category : str
            Une valeur de ``CATEGORIES``.
        paths : sequence of str
            Fichiers ou motifs relatifs à la racine du dépôt.
        assignee, acceptance : str
            Rôle attendu et critère de clôture.
        parent : int, optional
            Tâche dont la clôture dépend de cet élément.
        blocking : bool
            Interdit tout commit tant que l'élément est actif. Réservé aux
            risques non différables ; incompatible avec ``deferred``.
        hashes : mapping of str to str, optional
            Empreintes des fichiers à relire, figées à la demande ; requises
            pour une relecture.

        Raises
        ------
        BoardError
            Valeur invalide, parent inconnu ou relecture sans fichier.
        """
        self._choice(kind, KINDS, "type")
        self._choice(category, CATEGORIES, "catégorie")
        if kind == "deferred" and blocking:
            raise BoardError("un risque bloquant ne se diffère pas : créer une tâche")
        if kind == "review" and (not hashes or category not in ("code", "doc")):
            raise BoardError("une relecture exige des fichiers et la catégorie code ou doc")
        self._paths(paths)
        status = "recorded" if kind in ("decision", "handoff") else "open"
        stamp = now()
        with self._write() as db:
            if parent is not None:
                self._get(db, parent)
            cursor = db.execute(
                "INSERT INTO items(kind,category,title,body,status,blocking,author,"
                "assignee,parent,branch,paths,hashes,acceptance,evidence,rounds,"
                "created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,'',0,?,?)",
                (kind, category, self._text(title, MAX_TITLE, "titre", True),
                 self._text(body, MAX_BODY, "corps"), status, int(blocking),
                 self.actor, assignee, parent, self.branch, json.dumps(list(paths)),
                 json.dumps(dict(hashes or {})), self._text(acceptance, MAX_BODY, "critère"), stamp, stamp))
            item = int(cursor.lastrowid or 0)
            self._event(db, "add", item, {"kind": kind, "title": title})
        return item

    def _set(self, db: sqlite3.Connection, item: int, action: str,
             fields: Mapping[str, object], **detail: object) -> None:
        """Applique des champs connus et journalise le changement."""
        columns = ", ".join(f"{name}=?" for name in fields)
        db.execute(f"UPDATE items SET {columns}, updated=? WHERE id=?",
                   (*fields.values(), now(), item))
        self._event(db, action, item, {**fields, **detail})

    def update(self, item: int, *, status: str | None = None,
               assignee: str | None = None, note: str = "",
               paths: Sequence[str] | None = None,
               hashes: Mapping[str, str] | None = None) -> None:
        """Met à jour un élément actif, sans pouvoir le clore.

        Pour une relecture, remettre le statut ``open`` ou changer ``paths``
        exige de fournir les empreintes actuelles (``hashes``).

        Raises
        ------
        BoardError
            Élément clos, tâche déjà prise par un autre acteur, ou relecture
            bloquée après ``MAX_REVIEW_ROUNDS`` (seul ``user`` la rouvre).
        """
        fields: dict[str, object] = {}
        with self._write() as db:
            row = self._get(db, item)
            if row["status"] not in ACTIVE:
                raise BoardError(f"#{item} est clos ({row['status']})")
            if status is not None:
                self._choice(status, ("open", "in_progress", "blocked"), "statut")
                if (status == "in_progress" and row["status"] == "in_progress"
                        and row["assignee"] not in ("", self.actor)):
                    raise BoardError(f"#{item} déjà pris par {row['assignee']}")
                if self._arbitration(row) and self.actor != USER:
                    raise BoardError(
                        f"#{item} : {row['rounds']} cycles de correction, arbitrage utilisateur requis")
                fields["status"] = status
                if status == "in_progress" and assignee is None:
                    fields["assignee"] = self.actor
            if assignee is not None:
                fields["assignee"] = assignee
            if paths is not None:
                self._paths(paths)
                fields["paths"] = json.dumps(list(paths))
            if row["kind"] == "review" and (status == "open" or paths is not None):
                if not hashes:
                    raise BoardError("une relecture exige des fichiers")
                fields["hashes"] = json.dumps(dict(hashes))
            if note:
                fields["body"] = self._text(f"{row['body']}\n{note}", MAX_BODY, "corps")
            if not fields:
                raise BoardError("aucune modification demandée")
            self._set(db, item, "update", fields)

    def done(self, item: int, evidence: str) -> None:
        """Clôt une tâche ou un travail différé avec une preuve vérifiable.

        Raises
        ------
        BoardError
            Preuve absente, type non clôturable ainsi, ou enfants actifs.
        """
        evidence = self._text(evidence, MAX_BODY, "preuve", True)
        with self._write() as db:
            row = self._get(db, item)
            if row["kind"] not in ("task", "deferred"):
                raise BoardError(f"#{item} ({row['kind']}) ne se clôt pas avec done")
            if row["status"] not in ACTIVE:
                raise BoardError(f"#{item} est clos ({row['status']})")
            children = [r["id"] for r in db.execute(
                "SELECT id FROM items WHERE parent=? AND status IN (%s)"
                % ",".join("?" * len(ACTIVE)), (item, *ACTIVE))]
            if children:
                raise BoardError(f"#{item} : enfants non clos {children}")
            self._set(db, item, "done", {"status": "done", "evidence": evidence})

    def abandon(self, item: int, reason: str) -> None:
        """Abandonne un élément actif en conservant le motif."""
        reason = self._text(reason, MAX_BODY, "motif", True)
        with self._write() as db:
            row = self._get(db, item)
            if row["status"] not in ACTIVE:
                raise BoardError(f"#{item} est déjà clos")
            if self._arbitration(row) and self.actor != USER:
                raise BoardError(f"#{item} : arbitrage utilisateur requis")
            self._set(db, item, "abandon", {"status": "abandoned", "evidence": reason})

    def verdict(self, item: int, approved: bool, evidence: str,
                hashes: Mapping[str, str]) -> str:
        """Enregistre le verdict d'une relecture par un acteur distinct du demandeur.

        Parameters
        ----------
        item : int
            Relecture active.
        approved : bool
            Accord, ou demande de corrections.
        evidence : str
            Contrôles effectués et réserves.
        hashes : mapping of str to str
            Empreintes actuelles. Un accord exige qu'elles égalent celles de la
            demande : un fichier modifié pendant la relecture n'est pas approuvé.

        Returns
        -------
        str
            Nouveau statut : ``done``, ``changes_requested`` ou ``blocked``.
        """
        evidence = self._text(evidence, MAX_BODY, "constat", True)
        with self._write() as db:
            row = self._get(db, item)
            if row["kind"] != "review":
                raise BoardError(f"#{item} n'est pas une relecture")
            if row["status"] not in ("open", "in_progress"):
                raise BoardError(f"#{item} n'est pas à relire ({row['status']})")
            if self.actor.split("/")[0] == LOCAL:
                raise BoardError("le moteur local ne rend pas de verdict de relecture")
            if row["author"] == self.actor:
                raise BoardError("le demandeur ne peut pas valider sa propre relecture")
            if approved:
                asked = json.loads(row["hashes"])
                moved = [p for p in {**asked, **hashes} if asked.get(p) != hashes.get(p)]
                if moved:
                    raise BoardError("fichiers modifiés depuis la demande, à rouvrir "
                                     f"(update open) : {', '.join(sorted(moved)[:5])}")
                self._set(db, item, "verdict", {"status": "done", "evidence": evidence},
                          verdict="approved")
                return "done"
            rounds = row["rounds"] + 1
            status = "blocked" if rounds >= MAX_REVIEW_ROUNDS else "changes_requested"
            self._set(db, item, "verdict", {
                "status": status, "evidence": evidence, "rounds": rounds},
                verdict="changes")
        return status

    def send(self, recipient: str, kind: str, body: str, item: int | None = None) -> int:
        """Envoie un message ciblé à un rôle, un acteur ou ``user``."""
        self._choice(kind, MESSAGE_TYPES, "type de message")
        recipient = self._text(recipient, MAX_TITLE, "destinataire", True)
        with self._write() as db:
            if item is not None:
                self._get(db, item)
            cursor = db.execute(
                "INSERT INTO messages(ts,sender,recipient,type,item,body,acked)"
                " VALUES(?,?,?,?,?,?,'')",
                (now(), self.actor, recipient, kind, item,
                 self._text(body, MAX_BODY, "message", True)))
            message = int(cursor.lastrowid or 0)
            self._event(db, "send", item, {"message": message, "to": recipient, "type": kind})
        return message

    def ack(self, message: int) -> None:
        """Marque un message comme traité."""
        with self._write() as db:
            changed = db.execute("UPDATE messages SET acked=? WHERE id=? AND acked=''",
                                 (now(), message)).rowcount
            if not changed:
                raise BoardError(f"message {message} inconnu ou déjà traité")
            self._event(db, "ack", None, {"message": message})

    def event(self, action: str, detail: Mapping[str, object]) -> None:
        """Journalise une action sans élément associé (dérogation, contrôle)."""
        with self._write() as db:
            self._event(db, action, None, detail)

    def record(self, name: str, fingerprint: str, exit_code: int, seconds: float,
               summary: str) -> None:
        """Enregistre le résultat d'un contrôle pour une empreinte d'entrées."""
        with self._write() as db:
            db.execute(
                "INSERT INTO validations(ts,actor,name,fingerprint,exit_code,seconds,summary)"
                " VALUES(?,?,?,?,?,?,?)",
                (now(), self.actor, name, fingerprint, exit_code, seconds, summary[-500:]))
            self._event(db, "validate", None, {"name": name, "exit_code": exit_code})

    def valid(self, name: str, fingerprint: str) -> sqlite3.Row | None:
        """Retourne le dernier résultat pour ces entrées s'il est un succès."""
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM validations WHERE name=? AND fingerprint=?"
                " ORDER BY id DESC LIMIT 1", (name, fingerprint)).fetchone()
        return row if row is not None and row["exit_code"] == 0 else None

    def add_run(self, **values: object) -> int:
        """Enregistre une délégation ; retourne son identifiant.

        Les noms des arguments sont ceux des colonnes de ``runs``.
        """
        record = {"ts": now(), "actor": self.actor, "client": self.client, "item": None,
                  "model": "", "reason": "", "files": "{}", "attempts": 0, "wait_s": 0.0,
                  "seconds": 0.0, "returned_chars": 0, "outcome": "", "outcome_by": "",
                  "outcome_note": "", **values}
        self._choice(str(record["status"]), RUN_STATUSES, "statut")
        with self._write() as db:
            cursor = db.execute(
                f"INSERT INTO runs({','.join(record)}) VALUES({','.join('?' * len(record))})",
                tuple(record.values()))
            run = int(cursor.lastrowid or 0)
            self._event(db, "delegate", None, {
                "run": run, "task": record["task"], "engine": record["engine"],
                "status": record["status"], "reason": record["reason"]})
        return run

    def update_run(self, run: int, **values: object) -> None:
        """Complète une délégation enregistrée."""
        columns = ", ".join(f"{name}=?" for name in values)
        with self._write() as db:
            db.execute(f"UPDATE runs SET {columns} WHERE id=?", (*values.values(), run))

    def run(self, run: int) -> sqlite3.Row:
        """Retourne une délégation."""
        with self._connect() as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone()
        if row is None:
            raise BoardError(f"délégation r{run} inconnue")
        return row

    def runs(self, *, task: str | None = None, status: str | None = None,
             since: str = "", limit: int = 1000) -> list[sqlite3.Row]:
        """Liste les délégations, les plus récentes d'abord."""
        clauses, values = ["ts>=?"], [since]
        for name, value in (("task", task), ("status", status)):
            if value:
                clauses.append(f"{name}=?")
                values.append(value)
        with self._connect() as db:
            return db.execute(
                f"SELECT * FROM runs WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
                (*values, limit)).fetchall()

    def outcome(self, run: int, outcome: str, note: str) -> None:
        """Enregistre l'usage réel d'une production déléguée, une seule fois.

        Une production reprise ou rejetée exige un motif : il sert à décider si
        la tâche reste déléguée.
        """
        self._choice(outcome, OUTCOMES, "issue")
        note = self._text(note, MAX_BODY, "motif", outcome != "accepted")
        row = self.run(run)
        if row["status"] != "ok" or row["engine"] not in DELEGATES:
            raise BoardError(f"r{run} n'est pas une production déléguée")
        with self._write() as db:
            changed = db.execute(
                "UPDATE runs SET outcome=?, outcome_by=?, outcome_note=?"
                " WHERE id=? AND outcome=''", (outcome, self.actor, note, run)).rowcount
            if not changed:
                raise BoardError(f"r{run} a déjà une issue")
            self._event(db, "outcome", row["item"], {"run": run, "outcome": outcome, "note": note})

    def items(self, *, kind: str | None = None, status: str | None = None,
              active: bool = False, limit: int = 1000) -> list[sqlite3.Row]:
        """Liste les éléments, les plus récents d'abord."""
        clauses, values = ["1"], []
        if kind:
            clauses.append("kind=?")
            values.append(self._choice(kind, KINDS, "type"))
        if status:
            clauses.append("status=?")
            values.append(self._choice(status, STATUSES, "statut"))
        if active:
            clauses.append("status IN (%s)" % ",".join("?" * len(ACTIVE)))
            values.extend(ACTIVE)
        with self._connect() as db:
            return db.execute(
                f"SELECT * FROM items WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
                (*values, limit)).fetchall()

    def item(self, item: int) -> sqlite3.Row:
        """Retourne un élément complet."""
        with self._connect() as db:
            return self._get(db, item)

    def messages(self, recipient: str | None = None, pending: bool = True,
                 limit: int = 50) -> list[sqlite3.Row]:
        """Liste les messages d'un destinataire, sans les marquer comme traités.

        Un acteur ``fournisseur/rôle`` reçoit aussi les messages du rôle seul.
        """
        clauses, values = ["1"], []
        if recipient:
            clauses.append("recipient IN (?, ?)")
            values += [recipient, recipient.rpartition("/")[2]]
        if pending:
            clauses.append("acked=''")
        with self._connect() as db:
            return db.execute(
                f"SELECT * FROM messages WHERE {' AND '.join(clauses)}"
                " ORDER BY id DESC LIMIT ?", (*values, limit)).fetchall()

    def log(self, since: str = "", item: int | None = None, limit: int = 50) -> list[sqlite3.Row]:
        """Retourne les derniers événements d'audit, dans l'ordre chronologique."""
        clause, values = "ts>=?", [since]
        if item is not None:
            clause += " AND item=?"
            values.append(item)  # type: ignore[arg-type]
        with self._connect() as db:
            rows = db.execute(f"SELECT * FROM events WHERE {clause} ORDER BY id DESC LIMIT ?",
                              (*values, limit)).fetchall()
        return rows[::-1]

    def backup(self, target: Path) -> None:
        """Copie la base par l'API SQLite, sans écraser un fichier existant."""
        if target.exists():
            raise BoardError(f"{target} existe déjà")
        with self._connect() as db:
            copy = sqlite3.connect(target)
            try:
                db.backup(copy)
            finally:
                copy.close()
