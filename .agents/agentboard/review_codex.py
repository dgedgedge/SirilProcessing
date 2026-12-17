"""Relecture confiée à Codex (ChatGPT) : le rôle appliqué hors de l'assistant.

Seuls les rôles de ``ROLES`` sont admis. La commande assemble le contexte de la
relecture (chapitre ``docs/process`` complet, pages et différences de code de la
relecture, résultat de ``doccheck``), le soumet à Codex dans l'isolement des
prélectures (:mod:`agentboard.codex`), contrôle la réponse puis consigne le
verdict au nom de ``codex/<rôle>``. Tout échec rend la main à l'assistant, qui
applique alors le rôle lui-même. Voir ``docs/agents/DELEGATION.md``.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import time
from typing import Any

from . import codex
from .checks import SECRET
from .doccheck import check_pages
from .engine import EngineError
from .repo import Repo, RepoError, matches
from .store import MAX_BODY, Board, BoardError

ROLES = ("process-reviewer",)
CHAPTER = "docs/process/"
MAX_CONTEXT = 400_000  # caractères, environ 110 000 tokens
MAX_FINDINGS = 12
OUTPUT_DIR = "tmp/codex-review"  # réponses complètes, hors Git
READERS = ("non-spécialiste", "expert", "tous")
_OPAQUE = ["*.fit", "*.fits", "*.fts", "*.xisf", "*.log", "*.env", "*.pem"]
MAX_CHECKS = 400  # caractères de ``checks`` repris dans le constat
SCHEMA: dict[str, Any] = {
    "type": "object", "required": ["verdict", "findings", "checks"],
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": ["approve", "changes"]},
        "checks": {"type": "string", "maxLength": MAX_CHECKS},
        "findings": {"type": "array", "maxItems": MAX_FINDINGS, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["page", "line", "reader", "defect", "proposal"],
            "properties": {
                "page": {"type": "string"}, "line": {"type": "integer"},
                "reader": {"type": "string", "enum": list(READERS)},
                "defect": {"type": "string", "maxLength": 300},
                "proposal": {"type": "string", "maxLength": 400}}}}}}
INSTRUCTIONS = """\
Tu appliques le rôle « {role} » décrit ci-dessous à la relecture #{item}. Tu n'as
ni outil ni accès au dépôt : tout ce qu'il faut lire est fourni plus bas, à savoir
le chapitre docs/process complet, les pages de la relecture (numérotées par ligne)
et les différences de code depuis la base {base}. Les étapes du rôle qui
demandent une commande ou une écriture sur le tableau sont faites par l'outil qui
t'appelle : le résultat de doccheck est fourni, ton verdict sera consigné tel quel.

N'utilise aucun outil. Réponds uniquement par l'objet JSON demandé :
- verdict : "approve" si tu ne relèves aucun défaut, sinon "changes" ;
- findings : un défaut par entrée, {limit} au plus, les plus graves d'abord.
  page : chemin d'une page fournie ; line : numéro de ligne de cette page ;
  reader : lecteur gêné ("non-spécialiste", "expert" ou "tous") ;
  defect : le défaut, en une phrase ; proposal : la reformulation ou l'ajout
  proposé, assez précis pour être appliqué tel quel. Pour un traitement absent
  de la documentation : la page qui devrait le décrire, et la ligne où l'insérer ;
- checks : ce que tu as contrôlé, en deux phrases au plus."""


@dataclass(frozen=True)
class Outcome:
    """Issue d'une relecture confiée à Codex.

    Attributes
    ----------
    status : str
        ``ok`` (verdict consigné) ou ``remote`` (l'assistant applique le rôle).
    text : str
        Verdict et constats, ou motif du retour à l'assistant.
    """

    status: str
    text: str


def _numbered(text: str) -> str:
    """Numérote les lignes d'une page pour que les constats les citent."""
    return "\n".join(f"{n:4d}| {line}" for n, line in enumerate(text.splitlines(), 1))


def _binary(repo: Repo, path: str) -> bool:
    """Indique si un fichier du dépôt est binaire (octet nul en tête)."""
    with (repo.root / path).open("rb") as stream:
        return b"\0" in stream.read(8192)


def _read(repo: Repo, path: str) -> str:
    """Lit un fichier texte du dépôt, refusé s'il porte un secret apparent."""
    text = (repo.root / path).read_text(encoding="utf-8", errors="replace")
    if SECRET.search(text):
        raise BoardError(f"secret probable dans {path}")
    return text


def context(repo: Repo, row: Any, base: str) -> tuple[str, dict[str, int]]:
    """Assemble les sources d'une relecture.

    Parameters
    ----------
    repo : Repo
        Dépôt.
    row : sqlite3.Row
        Relecture.
    base : str
        Révision de référence des différences de code.

    Returns
    -------
    tuple
        Texte transmis, et nombre de lignes de chaque page fournie.

    Raises
    ------
    BoardError
        Secret apparent ou contexte trop volumineux.
    """
    known = set(repo.files())
    paths = repo.expand(json.loads(row["paths"]))
    chapter = sorted(f for f in known if f.startswith(CHAPTER) and f.endswith(".md"))
    pages = chapter + [p for p in paths if p.endswith(".md") and p not in chapter
                       and (repo.root / p).is_file()]
    lines, blocks = {}, []
    for page in pages:
        text = _read(repo, page)
        lines[page] = len(text.splitlines())
        blocks.append(f"=== PAGE {page} ===\n{_numbered(text)}")
    for path in paths:
        if path in lines:
            continue
        if matches(path.lower(), _OPAQUE):
            blocks.append(f"=== {path} (contenu non transmis : image ou journal) ===")
            continue
        present = (repo.root / path).is_file()
        if present and _binary(repo, path):
            blocks.append(f"=== {path} (contenu non transmis : fichier binaire) ===")
            continue
        # Différence calculée avant tout : un fichier supprimé n'a plus qu'elle.
        diff = repo.git("diff", "--no-color", "-U3", base, "--", path, check=False)
        if not present and not diff:
            blocks.append(f"=== {path} (absent, sans différence depuis la base) ===")
            continue
        if not diff and path not in known:
            continue
        if not diff:
            diff = (f"+++ {path} (nouveau)\n{_read(repo, path)}"
                    if not repo.git("ls-files", "--", path, check=False) else
                    f"--- {path} (inchangé depuis la base)")
        if SECRET.search(diff):
            raise BoardError(f"secret probable dans {path}")
        blocks.append(f"=== DIFF {path} ===\n{diff}")
    faults = check_pages(repo, pages)
    blocks.append("=== DOCCHECK ===\n" + ("\n".join(faults) or f"OK : {len(pages)} pages"))
    text = "\n\n".join(blocks)
    if len(text) > MAX_CONTEXT:
        raise BoardError(f"contexte trop volumineux ({len(text)} caractères, "
                         f"maximum {MAX_CONTEXT})")
    return text, lines


def _reject(finding: Any, lines: dict[str, int]) -> str:
    """Motif d'exclusion d'un constat, ou chaîne vide s'il est retenu."""
    if not isinstance(finding, dict):
        return "entrée illisible"
    page, line = finding.get("page"), finding.get("line")
    if not isinstance(page, str) or page not in lines:
        return "page non transmise"
    if type(line) is not int or not 1 <= line <= lines[page] + 1:
        return "ligne hors de la page"
    if finding.get("reader") not in READERS:
        return "lecteur inconnu"
    if not all(isinstance(finding.get(k), str) and finding[k].strip()
               for k in ("defect", "proposal")):
        return "défaut ou proposition vide"
    return ""


def check(output: Any, lines: dict[str, int]) -> tuple[bool, list[dict], dict[str, int]]:
    """Contrôle une réponse ; retourne accord, constats retenus et écartés.

    Un constat est écarté si sa page n'a pas été fournie, si sa ligne dépasse
    la page d'une ligne ou plus, ou si un champ est mal formé. Un accord
    accompagné de constats retenus devient une demande de corrections.

    Returns
    -------
    tuple
        Accord, constats retenus, et nombre de constats écartés par motif.

    Raises
    ------
    ValueError
        Réponse illisible ; demande de corrections, ou accord accompagné de
        constats, sans aucun constat retenu.
    """
    if not isinstance(output, dict) or output.get("verdict") not in ("approve", "changes"):
        raise ValueError("verdict absent")
    findings = output.get("findings")
    if not isinstance(findings, list):
        raise ValueError("findings absent")
    kept, dropped = [], {}
    for finding in findings:
        reason = _reject(finding, lines)
        if reason:
            dropped[reason] = dropped.get(reason, 0) + 1
        else:
            kept.append(finding)
    if not kept and findings:
        # Un accord qui signale des défauts est incohérent : rien n'est consigné.
        raise ValueError(f"{output['verdict']} avec {len(findings)} constat(s), "
                         "aucun vérifiable")
    approved = output["verdict"] == "approve" and not kept
    if not approved and not kept:
        raise ValueError("corrections demandées sans constat vérifiable")
    return approved, kept, dropped


def evidence(model: str, base: str, output: dict, kept: list[dict],
             dropped: dict[str, int], detail: str) -> str:
    """Rédige le constat consigné, borné à la taille admise par le tableau.

    La ligne qui désigne la réponse complète est toujours conservée.
    """
    reasons = ", ".join(f"{n} {reason}" for reason, n in dropped.items())
    checks = str(output.get("checks", "")).strip()[:MAX_CHECKS] or "non précisés"
    head = (f"Relecture Codex ({model}), base {base[:12]} : {len(kept)} constat(s)"
            + (f", {sum(dropped.values())} écarté(s) ({reasons})" if dropped else "")
            + f". Contrôles : {checks}")
    tail = f"\nRéponse complète : {detail}"
    body = [f"- {f['page']}:{f['line']} [{f['reader']}] {f['defect'].strip()[:300]} "
            f"→ {f['proposal'].strip()[:400]}" for f in kept]
    text = head[:MAX_BODY - len(tail)]
    for n, line in enumerate(body):
        more = f"\n… {len(body) - n} constat(s) de plus"
        if len(text) + len(line) + len(more) + len(tail) + 1 > MAX_BODY:
            text = (text + more)[:MAX_BODY - len(tail)]
            break
        text += "\n" + line
    return text + tail


def run(repo: Repo, data: Path, item: int, role: str, base: str = "") -> Outcome:
    """Confie la relecture ``item`` à Codex dans le rôle ``role``.

    Parameters
    ----------
    repo : Repo
        Dépôt.
    data : pathlib.Path
        Répertoire du tableau.
    item : int
        Relecture active.
    role : str
        Rôle appliqué, parmi ``ROLES``.
    base : str
        Révision de référence des différences de code ; défaut : dernier commit
        consolidé (``Repo.base``).

    Returns
    -------
    Outcome
        ``ok`` si le verdict de ``codex/<rôle>`` est consigné ; ``remote`` avec
        le motif sinon (Codex désactivé, quota épuisé, connexion perdue, délai,
        réponse invalide, contexte refusé).

    Raises
    ------
    BoardError
        Rôle non admis, base inconnue, élément absent, ni relecture, ni à relire.
    """
    if base:
        try:
            base = repo.git("rev-parse", "--verify", "--end-of-options",
                           f"{base}^{{commit}}").strip()
        except RepoError as error:
            raise BoardError(f"base inconnue : {base}") from error
    if role not in ROLES:
        raise BoardError(f"rôle non confié à Codex : {role} ; admis {', '.join(ROLES)}")
    reviewer = Board(data, f"{codex.NAME}/{role}", "cli", repo.branch)
    row = reviewer.item(item)
    if row["kind"] != "review" or row["status"] not in ("open", "in_progress"):
        raise BoardError(f"#{item} n'est pas une relecture à relire")
    paths = json.loads(row["paths"])
    asked = json.loads(row["hashes"] or "{}")
    current = repo.hashes(paths)
    moved = sorted(p for p in {**asked, **current} if asked.get(p) != current.get(p))
    if moved:
        # Ni Codex ni l'assistant ne relisent des fichiers changés depuis la demande.
        raise BoardError(f"fichiers modifiés depuis la demande, à rouvrir (update open) : "
                         f"{', '.join(moved[:5])}")

    def remote(reason: str) -> Outcome:
        return Outcome("remote", f"remote : {reason}. Appliquer le rôle {role} avec "
                                 f"l'assistant, relecture #{item}.")

    try:
        config = codex.load()
    except EngineError as error:
        return remote(f"configuration Codex invalide ({error})")
    if config is None:
        return remote("Codex non activé")
    try:
        base = base or repo.base()
        sources, lines = context(repo, row, base)
    except (BoardError, RepoError, OSError) as error:
        return remote(f"contexte refusé ({error})")
    role_text = (repo.root / f".agents/roles/{role}.md").read_text(encoding="utf-8")
    prompt = "\n\n".join([
        INSTRUCTIONS.format(role=role, item=item, base=base[:12], limit=MAX_FINDINGS),
        f"=== RÔLE ===\n{role_text.strip()}",
        f"=== RELECTURE #{item} ===\n{row['title']}\n{row['body'] or ''}\n"
        f"Fichiers : {', '.join(paths)}", sources])
    try:
        reply = codex.request(replace(config, max_seconds=config.review_seconds),
                              prompt, SCHEMA, repo.root)
    except codex.Exhausted as error:
        return remote(f"Codex : {error}")
    except EngineError as error:
        return remote(f"Codex : {error}")
    try:
        output = json.loads(reply.text)
        approved, kept, dropped = check(output, lines)
    except ValueError as error:
        return remote(f"réponse de Codex invalide ({error})")
    folder = repo.root / OUTPUT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    detail = f"{OUTPUT_DIR}/{item}-{time.strftime('%Y%m%dT%H%M%S')}.json"
    (repo.root / detail).write_text(json.dumps(
        {"item": item, "role": role, "model": reply.model, "base": base,
         "prompt_tokens": reply.prompt_tokens, "output_tokens": reply.output_tokens,
         "output": output}, ensure_ascii=False, indent=1), encoding="utf-8")
    text = evidence(reply.model, base, output, kept, dropped, detail)
    try:
        status = reviewer.verdict(item, approved, text, repo.hashes(paths))
    except BoardError as error:
        raise BoardError(f"{error} ; réponse de Codex conservée dans {detail}") from error
    tokens = (f" ; tokens Codex : {reply.prompt_tokens} en entrée, {reply.output_tokens} en sortie"
              if reply.prompt_tokens is not None else "")
    return Outcome("ok", f"#{item} {status} ({'approve' if approved else 'changes'}){tokens}\n{text}")
