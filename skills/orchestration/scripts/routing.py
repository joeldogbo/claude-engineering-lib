"""Agent Modèle IA : analyse d'une tâche, choix du modèle, estimation des jetons et du coût,
contrôle du contexte et des budgets, suivi de la consommation réelle, remplacement d'un fournisseur.

Aucun nom de modèle n'est écrit dans ce code : tout vient de config/models.json, surchargé par
.claude/models.json du projet.
"""
import datetime as _dt
import json
import os
import pathlib
import unicodedata
import urllib.error
import urllib.request

from common import (OrchError, SKILL, append_jsonl, deep_merge, new_id, now, project_claude,
                    read_json, read_jsonl, state_dir, today, write_json)

# --- configuration ----------------------------------------------------------------------------

def user_config_path():
    return pathlib.Path(os.environ.get("ORCH_USER_CONFIG") or project_claude() / "models.json")


def load_config():
    base = read_json(SKILL / "config" / "models.json")
    if base is None:
        raise OrchError("config/models.json introuvable : réinstallez la bibliothèque.")
    try:
        user = read_json(user_config_path(), {}) or {}
    except json.JSONDecodeError as e:
        raise OrchError(f"{user_config_path()} illisible ({e}) : corrigez le JSON, la configuration par défaut n'a pas été utilisée en silence.")
    cfg = deep_merge(base, user)
    # Les listes de modèles se remplacent par fournisseur, pas élément par élément.
    for name, prov in (user.get("providers") or {}).items():
        if "models" in prov:
            cfg["providers"][name]["models"] = prov["models"]
    validate_config(cfg)
    return cfg


def validate_config(cfg):
    tiers = cfg.get("tiers") or []
    if cfg.get("mode") not in ("auto", "manuel", "manual", "hybride", "hybrid"):
        raise OrchError(f"mode inconnu : {cfg.get('mode')!r} (auto, manuel ou hybride).")
    for pname, prov in cfg.get("providers", {}).items():
        for m in prov.get("models", []):
            if not m.get("id"):
                raise OrchError(f"modèle sans identifiant chez {pname}.")
            if m.get("tier") not in tiers:
                raise OrchError(f"{pname}/{m['id']} : niveau {m.get('tier')!r} absent de tiers.")


def save_user_config(changes):
    path = user_config_path()
    current = read_json(path, {}) or {}
    write_json(path, deep_merge(current, changes))
    return path


def mode_of(cfg):
    return {"manual": "manuel", "hybrid": "hybride"}.get(cfg["mode"], cfg["mode"])


# --- analyse de la tâche ----------------------------------------------------------------------

def _norm(text):
    text = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in text if unicodedata.category(c) != "Mn")

# Signaux pondérés (texte sans accents). Le niveau le plus fort l'emporte ; à égalité, le plus élevé.
SIGNALS = {
    "economique": ["renomme", "typo", "faute", "orthographe", "reformule", "traduis", "resume", "liste les",
                   "formate", "indentation", "commentaire", "changelog", "message de commit", "commit",
                   "explique", "c'est quoi", "qu'est-ce", "version", "tag"],
    "polyvalent": ["documente", "redige", "manuel", "analyse", "compare", "propose", "verifie",
                   "revue", "explique le code", "seo", "contenu", "plan de test"],
    "programmation": ["implemente", "developpe", "code", "endpoint", "api", "fonction", "classe", "composant",
                      "bug", "erreur", "refactor", "test", "migration", "requete", "sql", "script",
                      "formulaire", "integration", "webhook", "performance", "optimise"],
    "haut_de_gamme": ["architecture", "conception", "concois", "refonte", "strategie", "audit de securite",
                      "faille", "modelisation", "domaine metier", "decoupage", "scalab", "distribue",
                      "raisonnement", "arbitre", "feuille de route", "plan global", "cahier des charges",
                      "plusieurs modules", "de bout en bout", "concurrence", "cryptograph"],
}


def analyse(text, files=0, attempts=1, failures=0):
    t = _norm(text or "")
    scores = {tier: sum(1 for k in kws if k in t) for tier, kws in SIGNALS.items()}
    reasons = [f"{tier} : {', '.join(k for k in kws if k in t)}" for tier, kws in SIGNALS.items() if scores[tier]]
    order = list(SIGNALS)
    best = max(order, key=lambda k: (scores[k], order.index(k))) if any(scores.values()) else "polyvalent"
    if not any(scores.values()):
        reasons.append("aucun signal net : niveau polyvalent")
    # Taille : beaucoup de fichiers ou un long énoncé → au moins programmation.
    words = len(t.split())
    if (files >= 5 or words > 400) and order.index(best) < order.index("programmation"):
        best = "programmation"
        reasons.append(f"ampleur ({files} fichiers, {words} mots)")
    if files >= 15 and order.index(best) < order.index("haut_de_gamme"):
        best = "haut_de_gamme"
        reasons.append(f"{files} fichiers concernés")
    complexity = {"economique": "simple", "polyvalent": "intermédiaire", "programmation": "complexe",
                  "haut_de_gamme": "très complexe"}[best]
    return {"tier": best, "complexity": complexity, "scores": scores, "reasons": reasons,
            "attempts": attempts, "failures": failures}


# --- estimation -------------------------------------------------------------------------------

def estimate_tokens(cfg, text, file_paths=(), tier="polyvalent", extra_context=0):
    cpt = cfg["policy"].get("chars_per_token", 4) or 4
    chars = len(text or "")
    unreadable = []
    for p in file_paths:
        try:
            chars += pathlib.Path(p).stat().st_size
        except OSError:
            unreadable.append(str(p))
    tokens_in = int(chars / cpt) + int(extra_context)
    ratio = cfg["policy"].get("output_ratio", {}).get(tier, 1.0)
    tokens_out = max(200, int(tokens_in * ratio))
    return {"input": tokens_in, "output": tokens_out, "total": tokens_in + tokens_out,
            "method": f"approximation {cpt} caractères ≈ 1 jeton (±30 %) ; comptage exact : API count_tokens du fournisseur",
            "unreadable": unreadable}


def cost(model, tokens_in, tokens_out):
    pin, pout = model.get("price_in"), model.get("price_out")
    if pin is None or pout is None:
        return None
    return round(tokens_in / 1e6 * pin + tokens_out / 1e6 * pout, 6)


# --- sélection --------------------------------------------------------------------------------

def _models(cfg, unavailable=()):
    for pname, prov in cfg["providers"].items():
        if not prov.get("enabled") or not prov.get("available", True) or pname in unavailable:
            continue
        for m in prov.get("models", []):
            yield pname, m


def _find(cfg, tier, provider_order, unavailable):
    candidates = [(p, m) for p, m in _models(cfg, unavailable) if m["tier"] == tier]
    candidates.sort(key=lambda pm: provider_order.index(pm[0]) if pm[0] in provider_order else 99)
    return candidates[0] if candidates else None


def select(cfg, task="", agent=None, files=(), attempts=1, failures=0, unavailable=(), extra_context=0,
           provider=None, model=None):
    mode = mode_of(cfg)
    tiers = cfg["tiers"]
    pol = cfg["policy"]
    unavailable = set(unavailable) | {p for p, v in cfg["providers"].items() if v.get("available") is False}
    an = analyse(task, files=len(files), attempts=attempts, failures=failures)
    notes, switches = [], 0

    agent_tier = cfg.get("agent_tiers", {}).get(agent) if agent else None
    tier = an["tier"]
    if agent_tier and tiers.index(agent_tier) > tiers.index(tier):
        notes.append(f"niveau minimal de l'agent {agent} : {agent_tier}")
        tier = agent_tier
    if not agent_tier and agent:
        notes.append(f"agent {agent} sans niveau propre (défaut {cfg['agent_tiers'].get('_defaut')})")

    # Escalade : échecs successifs → niveau supérieur ; dernier recours seulement après N tentatives.
    if failures >= pol.get("escalate_after_failures", 1):
        steps = failures // max(1, pol.get("escalate_after_failures", 1))
        target = min(tiers.index(tier) + steps, tiers.index("haut_de_gamme"))
        if target > tiers.index(tier):
            notes.append(f"{failures} échec(s) : escalade de {tier} à {tiers[target]}")
            tier, switches = tiers[target], switches + 1
    last_resort = (pol.get("allow_last_resort", True) and attempts >= pol.get("last_resort_after_attempts", 3)
                   and failures >= 1 and tiers.index(tier) >= tiers.index("haut_de_gamme"))
    if last_resort:
        notes.append(f"problème persistant ({attempts} tentatives, {failures} échecs) : modèle de dernier recours")
        tier, switches = "dernier_recours", switches + 1

    prefs = cfg.get("preferences", {})
    if mode == "hybride":
        lo, hi = prefs.get("min_tier"), prefs.get("max_tier")
        if lo in tiers and tiers.index(tier) < tiers.index(lo):
            notes.append(f"préférence : niveau minimal {lo}")
            tier = lo
        if hi in tiers and tiers.index(tier) > tiers.index(hi) and tier != "dernier_recours":
            notes.append(f"préférence : niveau maximal {hi} (au lieu de {tier})")
            tier = hi

    order = [prefs.get("provider") or "anthropic"] + [p for p in cfg["providers"] if p != prefs.get("provider")]
    chosen = None
    if mode == "manuel" or provider or model:
        mp = provider or cfg["manual"].get("provider")
        mm = model or cfg["manual"].get("model")
        if not mp or not mm:
            raise OrchError("mode manuel : fournisseur et modèle requis (orch.py models set --mode manuel --provider P --model ID).")
        prov = cfg["providers"].get(mp)
        if not prov:
            raise OrchError(f"fournisseur inconnu : {mp}.")
        match = next((m for m in prov.get("models", []) if m["id"] == mm), None)
        if not match:
            raise OrchError(f"{mm} n'est pas déclaré chez {mp} : ajoutez-le à .claude/models.json (identifiant renvoyé par l'API).")
        if mp in unavailable or not prov.get("enabled"):
            notes.append(f"{mp} indisponible ou désactivé : remplacement proposé au même niveau")
            alt = _find(cfg, match["tier"], [p for p in order if p != mp], unavailable)
            if not alt:
                raise OrchError(f"{mp} indisponible et aucun modèle de niveau {match['tier']} ailleurs.")
            chosen, switches = alt, switches + 1
        else:
            chosen = (mp, match)
            notes.append("choix de l'utilisateur (mode manuel)")
            tier = match["tier"]
    else:
        chosen = _find(cfg, tier, order, unavailable)
        if chosen and chosen[0] != order[0]:
            notes.append(f"fournisseur préféré {order[0]} indisponible pour {tier} : remplacement par {chosen[0]}")
            switches += 1
        if not chosen:
            # Niveau absent : on monte d'abord (qualité), puis on descend, sans jamais atteindre le dernier recours par défaut.
            idx = tiers.index(tier)
            for alt_tier in tiers[idx + 1:tiers.index("dernier_recours")] + tiers[:idx][::-1]:
                chosen = _find(cfg, alt_tier, order, unavailable)
                if chosen:
                    notes.append(f"aucun modèle {tier} disponible : repli sur {alt_tier}")
                    tier, switches = alt_tier, switches + 1
                    break
    if not chosen:
        raise OrchError("aucun modèle disponible : tous les fournisseurs sont désactivés ou indisponibles.")
    pname, m = chosen

    est = estimate_tokens(cfg, task, files, tier, extra_context)
    ctx = m.get("context_tokens")
    context = {"limit": ctx, "ok": True}
    if ctx:
        safe = int(ctx * pol.get("context_safety_ratio", 0.8))
        if est["input"] > safe:
            context.update(ok=False, advice=f"entrée estimée {est['input']} > {safe} jetons utiles : découper la tâche ou ne joindre que les extraits utiles")
    else:
        context.update(ok=None, advice="limite de contexte non renseignée : orch.py models sync")
    if m.get("max_output_tokens") and est["output"] > m["max_output_tokens"]:
        context.update(ok=False, advice=f"sortie estimée {est['output']} > {m['max_output_tokens']} : découper la production")

    c = cost(m, est["input"], est["output"])
    decision = {
        "id": new_id("R"), "date": now(), "mode": mode, "agent": agent, "task": (task or "")[:160],
        "complexity": an["complexity"], "tier": tier, "provider": pname, "model": m["id"],
        "label": m.get("label"), "claude_code_alias": m.get("claude_code_alias"),
        "justification": "; ".join(an["reasons"] + notes),
        "tokens_estimated": est, "cost_estimated": c,
        "cost_note": None if c is not None else "tarif non renseigné pour ce modèle",
        "context": context, "attempts": attempts, "model_switches": switches,
    }
    decision["budget"] = budget_check(cfg, est["total"], c)
    return decision


# --- budgets et consommation -------------------------------------------------------------------

def ledger():
    return state_dir() / "usage.jsonl"


def totals(records=None):
    records = read_jsonl(ledger()) if records is None else records
    day, month = today(), today()[:7]
    t = {"day_tokens": 0, "month_tokens": 0, "month_cost": 0.0}
    for r in records:
        if r.get("type") != "usage":
            continue
        d = str(r.get("date", ""))[:10]
        tok = int(r.get("tokens_in", 0)) + int(r.get("tokens_out", 0))
        if d == day:
            t["day_tokens"] += tok
        if d[:7] == month:
            t["month_tokens"] += tok
            t["month_cost"] += float(r.get("cost") or 0)
    t["month_cost"] = round(t["month_cost"], 6)
    return t


def budget_check(cfg, tokens, cost_estimate):
    b = cfg.get("budgets", {})
    t = totals()
    over, warn = [], []
    checks = [("per_task_tokens", tokens, "jetons pour cette tâche"),
              ("daily_tokens", t["day_tokens"] + tokens, "jetons aujourd'hui"),
              ("monthly_tokens", t["month_tokens"] + tokens, "jetons ce mois-ci"),
              ("monthly_cost", t["month_cost"] + (cost_estimate or 0), "$ ce mois-ci")]
    for key, value, label in checks:
        cap = b.get(key)
        if cap in (None, 0):
            continue
        if value > cap:
            over.append(f"{label} : {round(value, 4)} > plafond {cap}")
        elif value > cap * b.get("warn_ratio", 0.8):
            warn.append(f"{label} : {round(value, 4)} / {cap}")
    action = "autorisée"
    if over:
        action = "suspendue" if b.get("on_limit", "suspend") == "suspend" else "alerte"
    return {"status": action, "over": over, "warnings": warn, "totals": t,
            "message": ("Tâche suspendue : plafond atteint (" + " ; ".join(over) + "). Relevez le plafond dans .claude/models.json ou confirmez explicitement.")
            if action == "suspendue" else None}


def record_route(decision):
    append_jsonl(ledger(), dict(decision, type="route"))


def record_usage(agent, model, provider, tokens_in, tokens_out, seconds=None, attempt=1, switched=False,
                 route_id=None, mission=None, status="ok", cfg=None):
    cfg = cfg or load_config()
    m = next((mm for _, mm in _models(cfg) if mm["id"] == model), None) or {}
    rec = {"type": "usage", "date": now(), "agent": agent, "provider": provider, "model": model,
           "tokens_in": int(tokens_in), "tokens_out": int(tokens_out), "seconds": seconds,
           "attempt": int(attempt), "switched": bool(switched), "route": route_id, "mission": mission,
           "status": status, "cost": cost(m, int(tokens_in), int(tokens_out))}
    append_jsonl(ledger(), rec)
    b = budget_check(cfg, 0, 0)
    return rec, b


def report(days=30):
    since = (_dt.date.today() - _dt.timedelta(days=days)).isoformat()
    recs = [r for r in read_jsonl(ledger()) if str(r.get("date", ""))[:10] >= since]
    usage = [r for r in recs if r.get("type") == "usage"]
    routes = {r["id"]: r for r in recs if r.get("type") == "route"}
    by_agent = {}
    for r in usage:
        a = by_agent.setdefault(r.get("agent") or "?", {"runs": 0, "tokens": 0, "cost": 0.0, "seconds": 0.0,
                                                          "attempts": 0, "switches": 0, "models": set(),
                                                          "estimated": 0})
        a["runs"] += 1
        a["tokens"] += r["tokens_in"] + r["tokens_out"]
        a["cost"] += r.get("cost") or 0
        a["seconds"] += r.get("seconds") or 0
        a["attempts"] = max(a["attempts"], r.get("attempt", 1))
        a["switches"] += 1 if r.get("switched") else 0
        a["models"].add(r.get("model"))
        if r.get("route") in routes:
            a["estimated"] += routes[r["route"]]["tokens_estimated"]["total"]
    for a in by_agent.values():
        a["models"] = sorted(m for m in a["models"] if m)
        a["cost"] = round(a["cost"], 6)
    return {"days": days, "totals": totals(), "agents": by_agent, "routes": len(routes), "runs": len(usage)}


# --- synchronisation avec les API -------------------------------------------------------------

def sync_models(cfg, provider, timeout=15):
    """Liste les identifiants réellement acceptés par l'API du fournisseur. N'écrit rien : renvoie le constat."""
    prov = cfg["providers"].get(provider)
    if not prov:
        raise OrchError(f"fournisseur inconnu : {provider}.")
    key = os.environ.get(prov.get("api_key_env") or "")
    if not key:
        raise OrchError(f"{prov.get('api_key_env')} absent de l'environnement : aucune requête envoyée.")
    url = prov.get("models_endpoint")
    if provider == "anthropic":
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        headers = {"Authorization": f"Bearer {key}"}
    found, after = [], None
    for _ in range(20):  # pagination bornée
        req = urllib.request.Request(url + (f"?limit=100&after_id={after}" if after and provider == "anthropic" else ""), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.load(resp)
        except urllib.error.HTTPError as e:
            raise OrchError(f"{provider} : HTTP {e.code} sur la liste des modèles (clé invalide ou droits insuffisants ?).")
        except (urllib.error.URLError, TimeoutError) as e:
            raise OrchError(f"{provider} injoignable ({e}) : marquez-le indisponible avec `orch.py models set --unavailable {provider}`.")
        for m in data.get("data", []):
            found.append({k: m.get(k) for k in ("id", "display_name", "max_input_tokens", "max_tokens") if m.get(k) is not None})
        if provider == "anthropic" and data.get("has_more") and data.get("last_id"):
            after = data["last_id"]
            continue
        break
    declared = {m["id"] for m in prov.get("models", [])}
    api_ids = {m["id"] for m in found}
    return {"provider": provider, "api_models": found,
            "declared_but_unknown": sorted(declared - api_ids),
            "available_not_declared": sorted(api_ids - declared)}


# --- présentation -----------------------------------------------------------------------------

def format_decision(d):
    est = d["tokens_estimated"]
    lines = [
        f"Modèle recommandé : {d['label'] or d['model']} ({d['provider']}/{d['model']}) — niveau {d['tier']}, tâche {d['complexity']}",
        f"Pour Claude Code : model = {d['claude_code_alias']}" if d.get("claude_code_alias") else "Pour Claude Code : aucun alias (fournisseur externe)",
        f"Justification : {d['justification']}",
        f"Jetons estimés : {est['input']} en entrée, {est['output']} en sortie ({est['method']})",
        f"Coût estimé : {d['cost_estimated']} $" if d["cost_estimated"] is not None else f"Coût estimé : {d['cost_note']}",
    ]
    if d["context"].get("advice"):
        lines.append(f"Contexte : {d['context']['advice']}")
    b = d["budget"]
    if b["status"] != "autorisée":
        lines.append(f"BUDGET : {b['message'] or 'plafond dépassé : ' + '; '.join(b['over'])}")
    elif b["warnings"]:
        lines.append("Budget proche du plafond : " + " ; ".join(b["warnings"]))
    lines.append(f"Décision {d['id']} · mode {d['mode']} · changements de modèle : {d['model_switches']}")
    return "\n".join(lines)


def agent_models(cfg, agents):
    """Modèle attribué à chaque agent installé, d'après son niveau minimal (tableau de bord, organigramme)."""
    out = {}
    order = [cfg.get("preferences", {}).get("provider") or "anthropic"] + list(cfg["providers"])
    for a in agents:
        tier = cfg.get("agent_tiers", {}).get(a) or cfg.get("agent_tiers", {}).get("_defaut", "polyvalent")
        found = _find(cfg, tier, order, set())
        out[a] = {"tier": tier, "model": found[1]["id"] if found else None,
                  "alias": found[1].get("claude_code_alias") if found else None,
                  "provider": found[0] if found else None}
    return out


__all__ = ["load_config", "select", "record_route", "record_usage", "report", "sync_models",
           "format_decision", "save_user_config", "agent_models", "analyse", "estimate_tokens", "budget_check"]


# --- modèle de chaque agent (champ `model:` lu nativement par Claude Code) ----------------------

def effective_tier(cfg, agent, proprietary=True):
    """Niveau d'un agent : surcharge de l'utilisateur, sinon défaut de la bibliothèque ; bornes du mode hybride."""
    tiers = cfg["tiers"]
    tier = cfg.get("agent_tiers", {}).get(agent)
    if tier is None:
        if not proprietary:
            return None  # agent personnalisé sans niveau : son champ model: reste celui de son auteur
        tier = cfg.get("agent_tiers", {}).get("_defaut", "polyvalent")
    if mode_of(cfg) == "hybride":
        lo, hi = cfg["preferences"].get("min_tier"), cfg["preferences"].get("max_tier")
        if lo in tiers and tiers.index(tier) < tiers.index(lo):
            tier = lo
        if hi in tiers and tiers.index(tier) > tiers.index(hi):
            tier = hi
    return tier if tier != "dernier_recours" else "haut_de_gamme"  # jamais de dernier recours par défaut


def claude_alias(cfg, tier):
    """Alias Claude Code d'un niveau (haiku, sonnet, opus...) : seuls les modèles Anthropic se lancent dans Claude Code."""
    if mode_of(cfg) == "manuel" and cfg["manual"].get("provider") == "anthropic":
        m = next((m for m in cfg["providers"]["anthropic"]["models"] if m["id"] == cfg["manual"].get("model")), None)
        if m and m.get("claude_code_alias"):
            return m["claude_code_alias"]
    prov = cfg["providers"].get("anthropic", {})
    m = next((m for m in prov.get("models", []) if m["tier"] == tier and m.get("claude_code_alias")), None)
    return m["claude_code_alias"] if m else None


def _set_model_line(raw, alias):
    nl = b"\r\n" if raw.split(b"\n", 1)[0].endswith(b"\r") else b"\n"  # fin de ligne du frontmatter
    lines = raw.split(nl)
    if not lines or lines[0].strip() != b"---":
        return None
    end = next((i for i, l in enumerate(lines[1:], 1) if l.strip() == b"---"), None)
    if end is None:
        return None
    body = [l for i, l in enumerate(lines) if not (0 < i < end and l.startswith(b"model:"))]
    end = next(i for i, l in enumerate(body[1:], 1) if l.strip() == b"---")
    body.insert(end, b"model: " + alias.encode())
    return nl.join(body)


def apply_agent_models(cfg=None, root=None, dry_run=False):
    import hashlib
    from common import frontmatter, lib_root
    import integrity
    cfg = cfg or load_config()
    root = pathlib.Path(root or lib_root())
    try:
        owned = set(integrity.manifest()["files"])
    except OrchError:
        owned = set()
    inst_manifest = root / ".claude-lib.manifest"
    inst_lines = inst_manifest.read_text(encoding="utf-8").split("\n") if inst_manifest.is_file() else []
    changed, unchanged = [], 0
    for p in sorted((root / "agents").glob("*.md")):
        fm = frontmatter(p)
        rel = f"agents/{p.name}"
        tier = effective_tier(cfg, p.stem, proprietary=rel in owned and fm.get("origin") not in ("custom", "third-party"))
        alias = claude_alias(cfg, tier) if tier else None
        if not alias or fm.get("model") == alias:
            unchanged += 1
            continue
        raw = p.read_bytes()
        new = _set_model_line(raw, alias)
        if new is None:
            continue
        changed.append({"agent": p.stem, "from": fm.get("model"), "to": alias, "tier": tier})
        if dry_run:
            continue
        p.write_bytes(new)
        old_h, new_h = hashlib.sha256(raw).hexdigest(), hashlib.sha256(new).hexdigest()
        # Manifeste de l'installateur : la ligne model: n'est pas une modification de l'utilisateur.
        inst_lines = [f"{new_h}  {rel}" if l == f"{old_h}  {rel}" else l for l in inst_lines]
    if changed and not dry_run and inst_lines:
        inst_manifest.write_bytes("\n".join(inst_lines).encode("utf-8"))
    return {"changed": changed, "unchanged": unchanged, "dry_run": dry_run}
