"""Missions et communication structurée entre agents.

Une mission a un identifiant, un responsable, un département, un agent exécutant, une priorité,
un modèle affecté, une estimation, un statut, des dates et un résultat attendu. Les transitions
de statut sont contrôlées ; une mission ne passe à « terminée » ou « validée » qu'avec un résultat
vérifiable (fichier, commande de test, commit ou URL).
"""
from common import OrchError, new_id, now, read_json, redact, state_dir, write_json

STATUSES = ["en_attente", "affectee", "en_cours", "en_verification", "bloquee", "a_corriger",
            "validee", "terminee", "echouee"]
LABELS = {"en_attente": "En attente", "affectee": "Affectée", "en_cours": "En cours",
          "en_verification": "En vérification", "bloquee": "Bloquée", "a_corriger": "À corriger",
          "validee": "Validée", "terminee": "Terminée", "echouee": "Échouée"}
ALIASES = {_k.replace("_", " "): _k for _k in STATUSES}
ALIASES.update({"attente": "en_attente", "affectée": "affectee", "en vérification": "en_verification",
                "bloquée": "bloquee", "à corriger": "a_corriger", "validée": "validee",
                "terminée": "terminee", "échouée": "echouee"})

TRANSITIONS = {
    "en_attente": {"affectee", "bloquee", "echouee"},
    "affectee": {"en_cours", "bloquee", "en_attente", "echouee"},
    "en_cours": {"en_verification", "bloquee", "echouee"},
    "en_verification": {"validee", "a_corriger", "echouee"},
    "bloquee": {"en_attente", "affectee", "en_cours", "echouee"},
    "a_corriger": {"en_cours", "echouee"},
    "validee": {"terminee", "a_corriger"},
    "terminee": set(),
    "echouee": {"en_attente"},
}
PRIORITIES = ["critique", "haute", "normale", "basse"]
MESSAGE_KINDS = ["resultat", "aide", "erreur", "amelioration", "relais", "blocage", "info"]
EVIDENCE_PREFIXES = ("fichier:", "test:", "commit:", "url:", "rapport:")


def _path():
    return state_dir() / "missions.json"


def load():
    return read_json(_path(), {"missions": {}}) or {"missions": {}}


def save(db):
    write_json(_path(), db)


def norm_status(s):
    key = (s or "").strip().lower()
    key = ALIASES.get(key, key.replace(" ", "_"))
    if key not in STATUSES:
        raise OrchError(f"statut inconnu : {s!r} ({', '.join(LABELS.values())}).")
    return key


def create(title, expected, department, agent=None, owner="regulateur", priority="normale", model=None,
           estimate=None, parent=None, created_by="utilisateur"):
    if not title or not expected:
        raise OrchError("titre et résultat attendu sont obligatoires.")
    if priority not in PRIORITIES:
        raise OrchError(f"priorité inconnue : {priority} ({', '.join(PRIORITIES)}).")
    db = load()
    if parent and parent not in db["missions"]:
        raise OrchError(f"mission parente introuvable : {parent}.")
    mid = new_id("M")
    status = "affectee" if agent else "en_attente"
    db["missions"][mid] = {
        "id": mid, "title": title, "expected": expected, "department": department, "owner": owner,
        "agent": agent, "priority": priority, "model": model, "estimate": estimate, "status": status,
        "parent": parent, "created": now(), "updated": now(), "ended": None, "result": None,
        "evidence": [], "history": [{"date": now(), "by": created_by, "to": status, "note": "création"}],
        "messages": [],
    }
    save(db)
    return db["missions"][mid]


def get(mid):
    m = load()["missions"].get(mid)
    if not m:
        raise OrchError(f"mission introuvable : {mid}.")
    return m


def transition(mid, status, by, note=None, result=None, evidence=(), agent=None):
    db = load()
    m = db["missions"].get(mid)
    if not m:
        raise OrchError(f"mission introuvable : {mid}.")
    new = norm_status(status)
    if new not in TRANSITIONS[m["status"]]:
        allowed = ", ".join(LABELS[s] for s in sorted(TRANSITIONS[m["status"]])) or "aucune (état final)"
        raise OrchError(f"{LABELS[m['status']]} → {LABELS[new]} interdit. Possibles : {allowed}.")
    if agent:
        m["agent"] = agent
    if new == "affectee" and not m["agent"]:
        raise OrchError("affectation sans agent : précisez --agent.")
    ev = [e for e in evidence if e]
    bad = [e for e in ev if not e.startswith(EVIDENCE_PREFIXES)]
    if bad:
        raise OrchError(f"preuve non reconnue : {bad[0]!r} (préfixes : {', '.join(EVIDENCE_PREFIXES)}).")
    if new in ("en_verification", "validee", "terminee"):
        if not (result or m.get("result")):
            raise OrchError(f"{LABELS[new]} exige un résultat (--result) : aucune tâche déclarée finie sans résultat.")
        if not (ev or m.get("evidence")):
            raise OrchError(f"{LABELS[new]} exige une preuve vérifiable (--evidence fichier:…, test:…, commit:…, url:… ou rapport:…).")
    if new == "validee" and by == m.get("agent"):
        raise OrchError("l'agent exécutant ne valide pas son propre travail : la validation revient au chef de service, au régulateur ou à l'utilisateur.")
    if new in ("bloquee", "a_corriger", "echouee") and not note:
        raise OrchError(f"{LABELS[new]} exige une explication (--note).")
    if result:
        m["result"] = result
    m["evidence"] = list(dict.fromkeys(m["evidence"] + ev))
    m["history"].append({"date": now(), "by": by, "from": m["status"], "to": new, "note": note})
    m["status"] = new
    m["updated"] = now()
    if new in ("terminee", "echouee"):
        m["ended"] = now()
    save(db)
    return m


def message(mid, sender, recipient, kind, text, context=None):
    """Message structuré entre agents, rattaché à une mission (demande d'aide, erreur, relais...)."""
    if kind not in MESSAGE_KINDS:
        raise OrchError(f"type de message inconnu : {kind} ({', '.join(MESSAGE_KINDS)}).")
    if not text:
        raise OrchError("message vide.")
    db = load()
    m = db["missions"].get(mid)
    if not m:
        raise OrchError(f"mission introuvable : {mid}.")
    msg = {"id": new_id("MSG"), "date": now(), "from": sender, "to": recipient, "kind": kind,
           "text": redact(text), "context": redact(context), "read": False}
    m["messages"].append(msg)
    if kind == "blocage" and m["status"] in TRANSITIONS and "bloquee" in TRANSITIONS[m["status"]]:
        m["history"].append({"date": now(), "by": sender, "from": m["status"], "to": "bloquee", "note": text})
        m["status"] = "bloquee"
    m["updated"] = now()
    save(db)
    return msg


def inbox(agent):
    out = []
    for m in load()["missions"].values():
        for msg in m["messages"]:
            if msg["to"] in (agent, "tous") and not msg["read"]:
                out.append(dict(msg, mission=m["id"], title=m["title"]))
    return out


def listing(status=None, agent=None, department=None):
    ms = list(load()["missions"].values())
    if status:
        s = norm_status(status)
        ms = [m for m in ms if m["status"] == s]
    if agent:
        ms = [m for m in ms if m["agent"] == agent]
    if department:
        ms = [m for m in ms if m["department"] == department]
    rank = {p: i for i, p in enumerate(PRIORITIES)}
    return sorted(ms, key=lambda m: (rank.get(m["priority"], 9), m["created"]))


def format_line(m):
    return (f"{m['id']}  [{LABELS[m['status']]}]  {m['priority']:<8}  {m['department']} / {m['agent'] or '—'}"
            f"  {m['title']}" + (f"  · modèle {m['model']}" if m.get("model") else ""))
