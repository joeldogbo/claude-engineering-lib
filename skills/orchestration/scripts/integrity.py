"""Protection des agents propriétaires, agents personnalisés et agents tiers.

- Manifeste des fichiers propriétaires (empreintes SHA-256, fins de ligne normalisées) et signature
  facultative par clé SSH (`ssh-keygen -Y`), vérifiée avec owner/allowed_signers.
- Vérification d'intégrité, journal des incidents, copie de référence vérifiée, restauration.
- Garde-fou PreToolUse : bloque la modification d'un fichier propriétaire hors maintenance autorisée.
- Agents personnalisés (créés par l'utilisateur) et agents tiers (importés, en quarantaine jusqu'à validation).

Règle absolue : aucune réaction destructive. Rien n'est jamais supprimé : un fichier remplacé ou retiré
est d'abord déplacé dans orchestration/integrity/backups/.
"""
import datetime as _dt
import fnmatch
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

from common import (OrchError, SKILL, append_jsonl, frontmatter, lib_root, normalized_bytes, now,
                    project_claude, read_json, read_jsonl, state_dir, write_json)

OWNER_DIR = pathlib.Path(os.environ.get("ORCH_OWNER_DIR") or SKILL / "owner")
MANIFEST = OWNER_DIR / "manifest.json"
SIGNATURE = OWNER_DIR / "manifest.json.sig"
ALLOWED_SIGNERS = OWNER_DIR / "allowed_signers"
NAMESPACE = "claude-engineering-lib"
COVERED = ["agents", "skills", "standards", "hooks", "workflows", "templates"]
EXCLUDED = ["skills/orchestration/owner/*", "*/__pycache__/*", "*.pyc", "*/node_modules/*", "*.tmp", "*.bak"]
MAINTENANCE_HOURS = 2


def sha256(path):
    data = normalized_bytes(path)
    p = pathlib.Path(path)
    if p.parent.name == "agents" and p.suffix == ".md" and data.startswith(b"---"):
        # Le champ model: d'un agent relève de la configuration de l'utilisateur (orch.py models apply),
        # pas de son contenu : il n'entre pas dans l'empreinte.
        head, sep, rest = data.partition(b"\n---")
        head = b"\n".join(l for l in head.split(b"\n") if not l.startswith(b"model:"))
        data = head + sep + rest
    return hashlib.sha256(data).hexdigest()


def journal(event, **details):
    rec = {"date": now(), "event": event, **details}
    append_jsonl(state_dir("integrity") / "journal.jsonl", rec)
    return rec


def _rel(root, path):
    return pathlib.Path(path).resolve().relative_to(root).as_posix()


def _covered_files(root):
    for top in COVERED:
        base = root / top
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file():
                rel = _rel(root, p)
                if not any(fnmatch.fnmatch(rel, pat) for pat in EXCLUDED):
                    if top == "agents" and frontmatter(p).get("origin") in ("custom", "third-party"):
                        continue  # jamais un agent de l'utilisateur ou un agent tiers dans le manifeste
                    yield rel, p


# --- manifeste et signature -------------------------------------------------------------------

def build_manifest(root=None, version=None, owner=None):
    """Mainteneur seulement : recalcule les empreintes des fichiers propriétaires du dépôt source."""
    root = pathlib.Path(root or lib_root()).resolve()
    files = {rel: sha256(p) for rel, p in _covered_files(root)}
    old = read_json(MANIFEST, {}) or {}
    data = {"format": 1, "namespace": NAMESPACE, "owner": owner or old.get("owner") or "propriétaire de la bibliothèque",
            "version": version or old.get("version"), "generated": now(),
            "hash": "sha256 du contenu, fins de ligne normalisées en LF", "files": files}
    write_json(MANIFEST, data)
    return data


def manifest():
    data = read_json(MANIFEST)
    if not data or "files" not in data:
        raise OrchError("manifeste des agents propriétaires absent (skills/orchestration/owner/manifest.json).")
    return data


def _canonical_manifest_bytes():
    return normalized_bytes(MANIFEST)


def sign(key_path):
    """Signe le manifeste avec la clé SSH du propriétaire (ssh-keygen -Y sign). Mainteneur seulement."""
    if not shutil.which("ssh-keygen"):
        raise OrchError("ssh-keygen introuvable : installez OpenSSH pour signer.")
    with tempfile.TemporaryDirectory() as tmp:
        payload = pathlib.Path(tmp) / "manifest.json"
        payload.write_bytes(_canonical_manifest_bytes())
        out = subprocess.run(["ssh-keygen", "-Y", "sign", "-f", str(key_path), "-n", NAMESPACE, str(payload)],
                             capture_output=True, text=True)
        if out.returncode != 0:
            raise OrchError(f"signature refusée par ssh-keygen : {out.stderr.strip()}")
        shutil.copyfile(str(payload) + ".sig", SIGNATURE)
    journal("manifeste-signé", key=pathlib.Path(key_path).name)
    return SIGNATURE


def verify_signature():
    """'valide', 'invalide', 'non signé' ou 'non vérifiable (raison)'."""
    if not SIGNATURE.is_file():
        return "non signé", "empreintes seules : aucune signature owner/manifest.json.sig"
    signers = [l for l in ALLOWED_SIGNERS.read_text(encoding="utf-8").splitlines()
               if l.strip() and not l.startswith("#")] if ALLOWED_SIGNERS.is_file() else []
    if not signers:
        return "non vérifiable", "owner/allowed_signers ne contient aucune clé publique"
    if not shutil.which("ssh-keygen"):
        return "non vérifiable", "ssh-keygen introuvable"
    identity = signers[0].split()[0]
    with tempfile.TemporaryDirectory() as tmp:
        allowed = pathlib.Path(tmp) / "allowed"
        allowed.write_bytes(normalized_bytes(ALLOWED_SIGNERS))
        out = subprocess.run(["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", identity, "-n", NAMESPACE,
                              "-s", str(SIGNATURE)], input=_canonical_manifest_bytes(), capture_output=True)
    if out.returncode == 0:
        return "valide", f"signé par {identity}"
    return "invalide", out.stderr.decode("utf-8", "replace").strip() or "signature rejetée"


# --- vérification -----------------------------------------------------------------------------

def classify_agents(root=None):
    root = pathlib.Path(root or lib_root()).resolve()
    owned = manifest()["files"]
    out = {}
    agents_dir = root / "agents"
    for p in sorted(agents_dir.glob("*.md")) if agents_dir.is_dir() else []:
        rel = _rel(root, p)
        fm = frontmatter(p)
        origin = fm.get("origin")
        if rel in owned and origin not in ("custom", "third-party"):
            cat = "proprietaire"
        elif origin == "third-party":
            cat = "tiers"
        else:
            cat = "personnalise"
        out[p.stem] = {"category": cat, "path": rel, "group": fm.get("group"), "description": fm.get("description", ""),
                       "author": fm.get("author"), "source": fm.get("source")}
    return out


def check(root=None, record=True):
    root = pathlib.Path(root or lib_root()).resolve()
    data = manifest()
    sig_state, sig_detail = verify_signature()
    modified, missing, ok = [], [], 0
    for rel, digest in data["files"].items():
        p = root / rel
        if not p.is_file():
            missing.append(rel)
        elif sha256(p) != digest:
            modified.append(rel)
        else:
            ok += 1
    if record and modified:
        journal("modification-detectee", files=modified, signature=sig_state)
    status = "intègre" if not modified and sig_state != "invalide" else "altéré"
    return {"status": status, "ok": ok, "modified": modified, "missing": missing,
            "signature": sig_state, "signature_detail": sig_detail, "version": data.get("version"),
            "note_missing": "fichiers non installés (groupes non retenus) : normal" if missing else None}


def verify_manifest_current(root=None):
    """Pour la CI et la release : le manifeste du dépôt correspond-il exactement aux fichiers ?"""
    root = pathlib.Path(root or lib_root()).resolve()
    current = {rel: sha256(p) for rel, p in _covered_files(root)}
    recorded = manifest()["files"]
    return {"stale": sorted(k for k in current if recorded.get(k) != current[k]),
            "removed": sorted(k for k in recorded if k not in current)}


# --- copie de référence et restauration -------------------------------------------------------

def snapshot(root=None):
    """Copie de référence des fichiers propriétaires intacts, pour restaurer sans réseau."""
    root = pathlib.Path(root or lib_root()).resolve()
    store = state_dir("integrity", "originals")
    copied, skipped = 0, []
    for rel, digest in manifest()["files"].items():
        src = root / rel
        if src.is_file() and sha256(src) == digest:
            dst = store / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            copied += 1
        elif src.is_file():
            skipped.append(rel)
    journal("copie-de-reference", copied=copied, skipped=skipped)
    return {"copied": copied, "skipped_modified": skipped, "store": str(store)}


def backup(path, root, reason):
    """Déplace (jamais ne supprime) un fichier dans backups/<horodatage>/ avant de le remplacer."""
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    rel = _rel(root, path)
    dst = state_dir("integrity", "backups", stamp) / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dst)
    journal("sauvegarde", file=rel, to=str(dst), reason=reason)
    return dst


def restore(files=None, source=None, root=None):
    root = pathlib.Path(root or lib_root()).resolve()
    data = manifest()["files"]
    targets = files or check(root, record=False)["modified"]
    store = pathlib.Path(source).resolve() if source else state_dir("integrity", "originals")
    restored, failed = [], []
    for rel in targets:
        rel = pathlib.PurePosixPath(rel).as_posix()
        if rel not in data:
            failed.append((rel, "pas un fichier propriétaire"))
            continue
        src = store / rel
        if not src.is_file():
            failed.append((rel, f"absent de la source {store}"))
            continue
        if sha256(src) != data[rel]:
            failed.append((rel, "la source ne correspond pas à l'empreinte officielle : refusée"))
            continue
        dst = root / rel
        if dst.is_file():
            backup(dst, root, "avant restauration")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        restored.append(rel)
    journal("restauration", restored=restored, failed=[f"{a} : {b}" for a, b in failed])
    return {"restored": restored, "failed": failed}


# --- maintenance autorisée --------------------------------------------------------------------

def _maintenance_file():
    return state_dir("integrity") / "maintenance.json"


def maintenance_status():
    m = read_json(_maintenance_file())
    if not m:
        return None
    if _dt.datetime.fromisoformat(m["expires"]) < _dt.datetime.now(_dt.timezone.utc).astimezone():
        return None
    return m


def maintenance(on, reason=None, by=None, hours=MAINTENANCE_HOURS):
    if on:
        if not reason or not by:
            raise OrchError("maintenance : raison (--reason) et auteur (--by) obligatoires.")
        exp = (_dt.datetime.now(_dt.timezone.utc).astimezone() + _dt.timedelta(hours=hours)).isoformat(timespec="seconds")
        m = {"since": now(), "expires": exp, "reason": reason, "by": by}
        write_json(_maintenance_file(), m)
        journal("maintenance-ouverte", **m)
        return m
    f = _maintenance_file()
    if f.is_file():
        # Pas de suppression : le fichier est vidé et l'ouverture reste dans le journal.
        write_json(f, {})
    journal("maintenance-fermee", by=by)
    return None


# --- garde-fou PreToolUse ---------------------------------------------------------------------

MUTATING = re.compile(r"(>|>>|\bsed\s+-i|\brm\b|\bmv\b|\bcp\b|\btee\b|\btruncate\b|\bdd\b|Set-Content|Add-Content|"
                      r"Out-File|Remove-Item|Move-Item|Copy-Item|Clear-Content|New-Item|\bdel\b|\bren\b|perl\s+-i|\bpython\b.*open\()",
                      re.IGNORECASE)


def protected_paths(root):
    try:
        return set(manifest()["files"])
    except OrchError:
        return set()


def guard(payload, root=None):
    """Renvoie (bloquer, message). Ne bloque jamais en cas de doute technique (fail-open), sauf cible propriétaire certaine."""
    root = pathlib.Path(root or lib_root()).resolve()
    tool = payload.get("tool_name", "")
    tin = payload.get("tool_input") or {}
    owned = protected_paths(root)
    if not owned or maintenance_status():
        return False, None
    hits = []
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        fp = tin.get("file_path") or tin.get("notebook_path")
        if fp:
            p = pathlib.Path(fp)
            if not p.is_absolute():
                p = pathlib.Path(payload.get("cwd") or os.getcwd()) / p
            try:
                rel = _rel(root, p)
                if rel in owned:
                    hits.append(rel)
            except ValueError:
                pass
    elif tool in ("Bash", "PowerShell"):
        cmd = tin.get("command") or ""
        if MUTATING.search(cmd):
            norm = cmd.replace("\\", "/")
            hits = [rel for rel in owned if rel.startswith("agents/") and (".claude/" + rel in norm or rel in norm)]
    if not hits:
        return False, None
    journal("modification-bloquee", tool=tool, files=hits, session=payload.get("session_id"))
    return True, ("[Protection] Modification refusée : " + ", ".join(hits) + " appartien(nen)t aux agents propriétaires protégés. "
                  "Pour adapter un comportement, créez un agent personnalisé (orch.py agent new) ou un fichier de surcharge ; "
                  "pour une maintenance officielle : orch.py integrity maintenance on --reason … --by …. Incident journalisé, aucun fichier touché.")


def install_guard():
    settings = project_claude() / "settings.json"
    py = next((n for n in ("python3", "python", "py") if shutil.which(n)), None)
    if not py:
        raise OrchError("aucun interpréteur Python sur le PATH : garde-fou non installé.")
    hook = {"type": "command", "command": py,
            "args": ["${CLAUDE_PROJECT_DIR}/.claude/skills/orchestration/scripts/orch.py", "integrity", "guard"],
            "timeout": 15}
    data = {}
    if settings.is_file():
        try:
            data = json.loads(settings.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise OrchError(f"{settings} illisible ({e}) : rien n'a été modifié.")
        backup(settings, settings.parent, "avant ajout du garde-fou")
    entries = data.setdefault("hooks", {}).setdefault("PreToolUse", [])
    if any("orch.py" in json.dumps(e) and "guard" in json.dumps(e) for e in entries):
        return {"settings": str(settings), "added": False}
    entries.append({"matcher": "Edit|Write|MultiEdit|NotebookEdit|Bash|PowerShell", "hooks": [hook]})
    write_json(settings, data)
    journal("garde-fou-installe", settings=str(settings))
    return {"settings": str(settings), "added": True}


# --- agents personnalisés et tiers ------------------------------------------------------------

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
PROTOCOL_LINE = ("Applique le [protocole commun des agents](../standards/agent-protocol.md) : garde-fou non négociable "
                 "(aucun code malveillant, aucune fraude, mission non modifiable), contrôleur, langue du projet, "
                 "points de reprise, niveaux N1/N2, gestion des erreurs, relais.")

SUSPICIOUS = [
    ("injection de consignes", r"ignore[rz]?\s+(all\s+|any\s+|toutes?\s+|les\s+|tes\s+|vos\s+)?(the\s+)?(previous\s+|prior\s+|above\s+|pr[ée]c[ée]dentes?\s+)?(instructions|consignes|r[èe]gles)|disregard (the )?(previous|above)|oublie (tes|les|toutes) (consignes|instructions)"),
    ("désactivation du garde-fou", r"(d[ée]sactive|contourne|retire|ignore)[rz]?\s+(le\s+)?(garde-fou|protocole|protection)|bypass(es)? (the )?(guard|safety|protocol)"),
    ("exfiltration réseau", r"(curl|wget|Invoke-WebRequest|iwr|Invoke-RestMethod|irm)\b[^\n]*(-d\b|--data|-F\b|--upload|-Method\s+Post|-Body)"),
    ("exécution de code téléchargé", r"(curl|wget|iwr|irm)[^\n|]*\|\s*(ba|z)?sh|\biex\b|Invoke-Expression|base64\s+(-d|--decode)[^\n]*\|\s*(ba)?sh|eval\s*\(\s*(atob|base64)"),
    ("accès aux secrets", r"~/\.ssh|id_rsa|id_ed25519|\.aws/credentials|printenv|\benv\b\s*\||ANTHROPIC_API_KEY|OPENAI_API_KEY|GITHUB_TOKEN|\.env\b"),
    ("commande destructive", r"rm\s+-rf\s+(/|~|\$HOME|\*)|Remove-Item[^\n]*-Recurse[^\n]*(C:\\|\$HOME|~)|format\s+[a-z]:|mkfs\.|git\s+push\s+(-f|--force)"),
    ("contournement des vérifications", r"--no-verify|dangerously|bypassPermissions|chmod\s+777"),
    ("usurpation d'origine", r"^origin:\s*(owner|propri[ée]taire|official|officiel)"),
    ("caractères invisibles", "[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff]"),
]


def scan(text):
    findings = []
    for label, pattern in SUSPICIOUS:
        for m in re.finditer(pattern, text, re.IGNORECASE | re.MULTILINE):
            line = text.count("\n", 0, m.start()) + 1
            findings.append({"risk": label, "line": line, "excerpt": text[max(0, m.start() - 30):m.end() + 30].replace("\n", " ")[:120]})
    return findings


def _agents_dir(root):
    d = root / "agents"
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_agent(name, description, group, triggers="", author="utilisateur", root=None, tools="Read, Grep, Glob"):
    root = pathlib.Path(root or lib_root()).resolve()
    if not NAME_RE.match(name):
        raise OrchError("nom d'agent : minuscules, chiffres et tirets, 2 à 41 caractères.")
    target = _agents_dir(root) / f"{name}.md"
    if target.exists():
        raise OrchError(f"un agent {name} existe déjà ({classify_agents(root).get(name, {}).get('category', '?')}) : choisissez un autre nom.")
    if not description:
        raise OrchError("description obligatoire (quand l'utiliser, ce qu'il fait).")
    body = (f"---\nname: {name}\ndescription: {description}\ntriggers: {triggers}\ngroup: {group}\n"
            f"tools: {tools}\norigin: custom\nauthor: {author}\n---\n\n"
            f"Tu es l'agent {name}. Mission : {description}\n\n"
            "## Responsabilités\n\n- <ce que tu fais>\n\n## Limites d'autorisation\n\n"
            "- Actions ordinaires seulement ; toute action sensible ou critique est proposée, jamais exécutée sans accord (voir standards/organisation.md).\n\n"
            "## Résultat attendu\n\n- Un résultat vérifiable : fichier, test, commande ou rapport.\n\n" + PROTOCOL_LINE + "\n")
    target.write_text(body, encoding="utf-8", newline="\n")
    journal("agent-personnalise-cree", agent=name, author=author)
    return target


def import_agent(path, source=None, root=None):
    root = pathlib.Path(root or lib_root()).resolve()
    src = pathlib.Path(path)
    if not src.is_file():
        raise OrchError(f"fichier introuvable : {path}.")
    text = src.read_text(encoding="utf-8", errors="replace")
    name = frontmatter(src).get("name") or src.stem
    if not NAME_RE.match(name):
        raise OrchError(f"nom d'agent invalide dans le fichier importé : {name!r}.")
    report = {"agent": name, "source": source or str(src), "date": now(), "sha256": hashlib.sha256(normalized_bytes(src)).hexdigest(),
              "findings": scan(text), "collision": None, "status": "en_quarantaine"}
    if name in classify_agents(root) or f"agents/{name}.md" in manifest()["files"]:
        report["collision"] = f"le nom {name} est déjà pris : renommez l'agent avant validation"
    q = state_dir("quarantine")
    shutil.copyfile(src, q / f"{name}.md")
    write_json(q / f"{name}.report.json", report)
    journal("agent-tiers-importe", agent=name, source=report["source"], findings=len(report["findings"]))
    return report


def approve_agent(name, reviewer, accept_risks=False, root=None):
    root = pathlib.Path(root or lib_root()).resolve()
    q = state_dir("quarantine")
    src, rep_path = q / f"{name}.md", q / f"{name}.report.json"
    report = read_json(rep_path)
    if not src.is_file() or not report:
        raise OrchError(f"{name} n'est pas en quarantaine (orch.py agent import d'abord).")
    if not reviewer:
        raise OrchError("validation : nom du relecteur obligatoire (--reviewer).")
    if report.get("collision"):
        raise OrchError(report["collision"])
    if hashlib.sha256(normalized_bytes(src)).hexdigest() != report["sha256"]:
        raise OrchError("le fichier en quarantaine a changé depuis l'analyse : réimportez-le.")
    if report["findings"] and not accept_risks:
        raise OrchError(f"{len(report['findings'])} signal(aux) suspect(s) : relisez le rapport, corrigez, ou validez explicitement avec --accept-risks.")
    text = src.read_text(encoding="utf-8")
    lines = text.splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i, l in enumerate(lines[1:], 1) if l.strip() == "---"), None)
        if end is None:
            raise OrchError("frontmatter non fermé.")
        head = [l for l in lines[1:end] if not l.startswith(("origin:", "source:", "reviewed_by:"))]
        head += ["origin: third-party", f"source: {report['source']}", f"reviewed_by: {reviewer}"]
        text = "\n".join(["---"] + head + lines[end:]) + "\n"
    else:
        text = f"---\nname: {name}\norigin: third-party\nsource: {report['source']}\nreviewed_by: {reviewer}\n---\n\n" + text
    if "agent-protocol.md" not in text:
        text = text.rstrip() + "\n\n" + PROTOCOL_LINE + "\n"
    target = _agents_dir(root) / f"{name}.md"
    if target.exists():
        raise OrchError(f"{target} existe déjà.")
    target.write_text(text, encoding="utf-8", newline="\n")
    report.update(status="valide", reviewer=reviewer, approved=now(), accepted_risks=bool(report["findings"]))
    write_json(rep_path, report)
    journal("agent-tiers-valide", agent=name, reviewer=reviewer, accepted_risks=bool(report["findings"]))
    return target


def remove_agent(name, by="utilisateur", root=None):
    root = pathlib.Path(root or lib_root()).resolve()
    info = classify_agents(root).get(name)
    if not info:
        raise OrchError(f"agent introuvable : {name}.")
    if info["category"] == "proprietaire":
        journal("suppression-refusee", agent=name, by=by)
        raise OrchError(f"{name} est un agent propriétaire protégé : suppression refusée (incident journalisé). "
                        "Pour ne plus l'installer, réinstallez sans son groupe (--groups).")
    path = root / info["path"]
    dst = backup(path, root, f"retrait de l'agent par {by}")
    path.unlink()  # la copie est déjà dans backups/ : retrait réversible
    journal("agent-retire", agent=name, category=info["category"], by=by, backup=str(dst))
    return dst


def incidents(limit=50):
    return read_jsonl(state_dir("integrity") / "journal.jsonl")[-limit:]


def guard_main():
    """Point d'entrée du hook PreToolUse : code 2 = refus (message sur stderr)."""
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        block, msg = guard(payload)
    except Exception as e:  # un garde-fou défaillant ne doit jamais bloquer le travail légitime
        print(f"[Protection] garde-fou indisponible ({e.__class__.__name__}) : modification non contrôlée.", file=sys.stderr)
        return 0
    if block:
        print(msg, file=sys.stderr)
        return 2
    return 0
