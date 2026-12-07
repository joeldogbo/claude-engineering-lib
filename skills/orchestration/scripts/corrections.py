"""Correction et amélioration continue : proposer, appliquer, refuser, modifier, annuler, restaurer.

Chaque correction garde : date, agent concerné, problème, cause probable, fichier, avant/après, auteur,
portée (projet ou agent), tests et statut de validation. Une correction sensible attend une validation
explicite ; une correction d'agent propriétaire exige en plus une maintenance autorisée. Après
application, la commande de test tourne ; si elle échoue, la correction est retirée automatiquement.
"""
import difflib
import fnmatch
import pathlib
import shutil
import subprocess

import integrity
from common import OrchError, append_jsonl, lib_root, new_id, now, read_json, state_dir, write_json

STATUSES = ["proposee", "modifiee", "refusee", "appliquee", "echec_tests", "annulee"]
SENSITIVE_PATTERNS = ["*.env", "*.env.*", "*secret*", "*credential*", "*migrations/*", "*migration*",
                      ".github/workflows/*", "*docker-compose*", "*Dockerfile*", "*deploy*", "*prod*",
                      "*settings.json", "*permissions*", "*.claude/agents/*", "*CLAUDE.md", "*claude-lib.md",
                      "*hooks/*", "*standards/agent-protocol.md"]


def _db_path():
    return state_dir("corrections") / "corrections.json"


def _load():
    return read_json(_db_path(), {"corrections": {}}) or {"corrections": {}}


def _save(db):
    write_json(_db_path(), db)


def _history(event, c, **extra):
    append_jsonl(state_dir("corrections") / "history.jsonl",
                 {"date": now(), "event": event, "id": c["id"], "agent": c["agent"], "scope": c["scope"],
                  "file": c["file"], "status": c["status"], "author": c["author"], **extra})


def _resolve(file):
    p = pathlib.Path(file)
    return p if p.is_absolute() else (pathlib.Path.cwd() / p)


def _read(path):
    """Contenu exact, fins de ligne comprises (pas de conversion CRLF → LF)."""
    return pathlib.Path(path).read_bytes().decode("utf-8")


def _write(path, text):
    pathlib.Path(path).write_bytes(text.encode("utf-8"))


def _eol(text, fragment):
    """Adapte un fragment aux fins de ligne du fichier (CRLF sous Windows)."""
    if "\r\n" in text and "\r\n" not in fragment:
        return fragment.replace("\n", "\r\n")
    return fragment


def _owned_rel(path):
    root = lib_root()
    try:
        rel = path.resolve().relative_to(root).as_posix()
    except ValueError:
        return None
    try:
        return rel if rel in integrity.manifest()["files"] else None
    except OrchError:
        return None


def sensitivity(path, scope):
    reasons = []
    posix = path.as_posix()
    if scope == "agent":
        reasons.append("correction d'un agent")
    if _owned_rel(path):
        reasons.append("fichier propriétaire protégé")
    for pat in SENSITIVE_PATTERNS:
        if fnmatch.fnmatch(posix, pat) or fnmatch.fnmatch(path.name, pat):
            reasons.append(f"fichier sensible ({pat})")
            break
    return reasons


def propose(agent, problem, cause, file, old, new, author, scope="projet", test_cmd=None):
    if scope not in ("projet", "agent"):
        raise OrchError("portée : projet ou agent.")
    for label, v in (("agent", agent), ("problème", problem), ("cause", cause), ("auteur", author)):
        if not v:
            raise OrchError(f"{label} obligatoire.")
    path = _resolve(file)
    if not path.is_file():
        raise OrchError(f"fichier introuvable : {file}.")
    text = _read(path)
    if old is None or new is None or old == new:
        raise OrchError("texte avant (--old) et après (--new) requis et différents.")
    count = text.count(_eol(text, old))
    if count != 1:
        raise OrchError(f"le texte à remplacer apparaît {count} fois dans {file} : il doit être unique (ajoutez du contexte).")
    reasons = sensitivity(path, scope)
    c = {"id": new_id("C"), "date": now(), "agent": agent, "problem": problem, "cause": cause,
         "file": str(path), "old": old, "new": new, "author": author, "scope": scope,
         "sensitive": reasons, "requires_validation": bool(reasons), "test_cmd": test_cmd,
         "status": "proposee", "validated_by": None, "tests": None, "backup": None, "revisions": []}
    db = _load()
    db["corrections"][c["id"]] = c
    _save(db)
    _history("proposee", c, problem=problem, cause=cause)
    return c


def get(cid):
    c = _load()["corrections"].get(cid)
    if not c:
        raise OrchError(f"correction introuvable : {cid}.")
    return c


def diff(c):
    before = c["old"].splitlines(keepends=True)
    after = c["new"].splitlines(keepends=True)
    return "".join(difflib.unified_diff(before, after, fromfile=f"avant · {c['file']}", tofile=f"après · {c['file']}"))


def modify(cid, new, by):
    db = _load()
    c = db["corrections"].get(cid)
    if not c:
        raise OrchError(f"correction introuvable : {cid}.")
    if c["status"] not in ("proposee", "modifiee", "echec_tests"):
        raise OrchError(f"correction {c['status']} : modification impossible.")
    c["revisions"].append({"date": now(), "by": by, "previous": c["new"]})
    c["new"], c["status"], c["validated_by"] = new, "modifiee", None
    _save(db)
    _history("modifiee", c, by=by)
    return c


def refuse(cid, reason, by):
    if not reason:
        raise OrchError("raison du refus obligatoire.")
    db = _load()
    c = db["corrections"].get(cid)
    if not c:
        raise OrchError(f"correction introuvable : {cid}.")
    if c["status"] not in ("proposee", "modifiee", "echec_tests"):
        raise OrchError(f"correction {c['status']} : refus impossible (annulez-la si elle est appliquée).")
    c["status"], c["refusal"] = "refusee", {"date": now(), "by": by, "reason": reason}
    _save(db)
    _history("refusee", c, reason=reason, by=by)
    return c


def _run_tests(cmd, timeout=900):
    if not cmd:
        return {"command": None, "passed": None, "note": "aucune commande de test : résultat non vérifié"}
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout,
                             encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        return {"command": cmd, "passed": False, "note": f"délai de {timeout} s dépassé"}
    tail = (out.stdout + out.stderr).strip().splitlines()[-15:]
    return {"command": cmd, "passed": out.returncode == 0, "code": out.returncode, "tail": tail}


def apply(cid, by, approve=False, test_cmd=None):
    db = _load()
    c = db["corrections"].get(cid)
    if not c:
        raise OrchError(f"correction introuvable : {cid}.")
    if c["status"] not in ("proposee", "modifiee"):
        raise OrchError(f"correction {c['status']} : application impossible.")
    if c["requires_validation"] and not approve:
        raise OrchError("correction sensible (" + ", ".join(c["sensitive"]) + ") : validation humaine requise (--approve, après lecture du diff).")
    path = pathlib.Path(c["file"])
    owned = _owned_rel(path)
    if owned and not integrity.maintenance_status():
        integrity.journal("correction-refusee-agent-protege", correction=cid, file=owned, by=by)
        raise OrchError(f"{owned} est un fichier propriétaire : ouvrez d'abord une maintenance autorisée (orch.py integrity maintenance on).")
    text = _read(path)
    old, new = _eol(text, c["old"]), _eol(text, c["new"])
    if text.count(old) != 1:
        raise OrchError("le fichier a changé depuis la proposition : le texte « avant » n'est plus unique ou a disparu. Refaites la proposition.")
    store = state_dir("corrections", "backups", cid)
    bak = store / path.name
    shutil.copy2(path, bak)
    _write(path, text.replace(old, new, 1))
    c["backup"], c["validated_by"], c["applied"] = str(bak), (by if c["requires_validation"] else None), now()
    tests = _run_tests(test_cmd or c.get("test_cmd"))
    c["tests"] = tests
    if tests["passed"] is False:
        shutil.copy2(bak, path)  # régression : retour à l'état d'avant, sans toucher au test
        c["status"] = "echec_tests"
        _save(db)
        _history("echec_tests", c, tests=tests)
        return c
    c["status"] = "appliquee"
    _versions(path, bak, cid)
    _save(db)
    _history("appliquee", c, tests=tests, by=by)
    return c


def _versions(path, backup_file, cid):
    idx = state_dir("corrections") / "versions.json"
    data = read_json(idx, {}) or {}
    data.setdefault(str(path), []).append({"date": now(), "correction": cid, "backup": str(backup_file)})
    write_json(idx, data)


def undo(cid, by):
    db = _load()
    c = db["corrections"].get(cid)
    if not c:
        raise OrchError(f"correction introuvable : {cid}.")
    if c["status"] != "appliquee":
        raise OrchError(f"correction {c['status']} : rien à annuler.")
    path = pathlib.Path(c["file"])
    current = _read(path)
    old, new = _eol(current, c["old"]), _eol(current, c["new"])
    if not new:
        raise OrchError("correction de suppression : annulez-la avec restore (version d'avant la correction).")
    if current.count(new) != 1:
        raise OrchError("le fichier a été modifié depuis : annulation automatique refusée pour ne rien écraser. Utilisez restore après vérification.")
    if _owned_rel(path) and not integrity.maintenance_status():
        raise OrchError("fichier propriétaire : maintenance autorisée requise pour l'annulation.")
    _write(path, current.replace(new, old, 1))
    c["status"], c["undone"] = "annulee", {"date": now(), "by": by}
    _save(db)
    _history("annulee", c, by=by)
    return c


def versions(file):
    data = read_json(state_dir("corrections") / "versions.json", {}) or {}
    return data.get(str(_resolve(file)), [])


def restore(file, index, by):
    """Restaure la version d'avant la correction n° index (0 = la plus ancienne) ; l'état actuel est sauvegardé d'abord."""
    path = _resolve(file)
    vs = versions(file)
    if not vs:
        raise OrchError(f"aucune version enregistrée pour {file}.")
    if not -len(vs) <= index < len(vs):
        raise OrchError(f"version {index} inexistante (0 à {len(vs) - 1}).")
    if _owned_rel(path) and not integrity.maintenance_status():
        raise OrchError("fichier propriétaire : maintenance autorisée requise.")
    src = pathlib.Path(vs[index]["backup"])
    if not src.is_file():
        raise OrchError(f"sauvegarde introuvable : {src}.")
    keep = state_dir("corrections", "backups", "avant-restauration-" + new_id("V")) / path.name
    shutil.copy2(path, keep)
    shutil.copy2(src, path)
    append_jsonl(state_dir("corrections") / "history.jsonl",
                 {"date": now(), "event": "restauration", "file": str(path), "version": index,
                  "from_correction": vs[index]["correction"], "kept": str(keep), "by": by})
    return {"file": str(path), "restored_from": str(src), "previous_kept": str(keep)}


def listing(status=None, scope=None):
    cs = list(_load()["corrections"].values())
    if status:
        cs = [c for c in cs if c["status"] == status]
    if scope:
        cs = [c for c in cs if c["scope"] == scope]
    return sorted(cs, key=lambda c: c["date"])
