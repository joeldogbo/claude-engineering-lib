#!/usr/bin/env python3
"""Orchestration des agents : modèles IA, missions, protection, corrections, organigramme, supervision.

Usage : python orch.py <commande> ... (python orch.py -h pour la liste). Bibliothèque standard seulement.
Codes de sortie : 0 succès · 1 erreur expliquée · 2 modification bloquée (garde-fou) · 3 tâche suspendue (budget).
"""
import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import corrections  # noqa: E402
import dashboard  # noqa: E402
import integrity  # noqa: E402
import missions  # noqa: E402
import org  # noqa: E402
import routing  # noqa: E402
from common import OrchError, emit, redact  # noqa: E402

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass


def out(data, args, text=None):
    if not emit(data, getattr(args, "json", False)):
        print(redact(text if text is not None else json.dumps(data, ensure_ascii=False, indent=2)))


# --- commandes ---------------------------------------------------------------------------------

def cmd_route(a):
    cfg = routing.load_config()
    d = routing.select(cfg, a.task, agent=a.agent, files=a.files or (), attempts=a.attempts, failures=a.failures,
                       unavailable=a.unavailable or (), provider=a.provider, model=a.model)
    if not a.no_record:
        routing.record_route(d)
    out(d, a, routing.format_decision(d))
    return 3 if d["budget"]["status"] == "suspendue" else 0


def cmd_usage(a):
    if a.action == "record":
        rec, b = routing.record_usage(a.agent, a.model, a.provider, a.tokens_in, a.tokens_out, a.seconds, a.attempt,
                                      a.switched, a.route, a.mission, a.status)
        msg = f"Enregistré : {rec['agent']} · {rec['model']} · {rec['tokens_in'] + rec['tokens_out']} jetons · coût {rec['cost'] if rec['cost'] is not None else 'tarif non renseigné'}"
        if b["over"]:
            msg += "\nPLAFOND DÉPASSÉ : " + " ; ".join(b["over"]) + " — les prochaines tâches seront suspendues."
        elif b["warnings"]:
            msg += "\nProche du plafond : " + " ; ".join(b["warnings"])
        out({"record": rec, "budget": b}, a, msg)
        return 0
    r = routing.report(a.days)
    lines = [f"{a.days} derniers jours : {r['runs']} exécutions, {r['routes']} décisions de routage",
             f"Aujourd'hui {r['totals']['day_tokens']} jetons · ce mois {r['totals']['month_tokens']} jetons · {r['totals']['month_cost']} $"]
    for name, x in sorted(r["agents"].items(), key=lambda kv: -kv[1]["tokens"]):
        lines.append(f"  {name:<22} {x['tokens']:>10} jetons  {x['cost']:>9} $  {x['runs']} exéc.  {x['switches']} changement(s)  {', '.join(x['models'])}")
    out(r, a, "\n".join(lines))
    return 0


def cmd_models(a):
    cfg = routing.load_config()
    if a.action == "show":
        lines = [f"Mode : {routing.mode_of(cfg)} · fournisseur préféré : {cfg['preferences'].get('provider')}"]
        for p, prov in cfg["providers"].items():
            state = "actif" if prov.get("enabled") and prov.get("available", True) else "inactif"
            lines.append(f"{prov.get('label', p)} ({state})")
            for m in prov.get("models", []):
                lines.append(f"  {m['tier']:<16} {m['id']:<22} contexte {m.get('context_tokens') or '?'}  {m.get('price_in')}/{m.get('price_out')} $/M")
        lines.append("Budgets : " + json.dumps(cfg["budgets"], ensure_ascii=False))
        out(cfg, a, "\n".join(lines))
        return 0
    if a.action == "sync":
        r = routing.sync_models(cfg, a.provider)
        out(r, a, f"{len(r['api_models'])} modèles chez {a.provider}. Déclarés mais inconnus de l'API : {r['declared_but_unknown'] or 'aucun'}. "
                  f"Disponibles non déclarés : {', '.join(r['available_not_declared'][:15]) or 'aucun'}")
        return 0
    if a.action == "apply":
        r = routing.apply_agent_models(cfg, dry_run=a.dry_run)
        out(r, a, _apply_text(r))
        return 0
    changes = {}
    if a.mode:
        changes["mode"] = {"manual": "manuel", "hybrid": "hybride"}.get(a.mode, a.mode)
    if a.mode in ("manuel", "manual") or (a.provider and a.model):
        changes["manual"] = {"provider": a.provider, "model": a.model}
    prefs = {k: v for k, v in (("provider", a.provider_pref), ("min_tier", a.min_tier), ("max_tier", a.max_tier)) if v}
    if prefs:
        changes["preferences"] = prefs
    budgets = {k: v for k, v in (("daily_tokens", a.daily_tokens), ("monthly_tokens", a.monthly_tokens),
                                 ("monthly_cost", a.monthly_cost), ("per_task_tokens", a.per_task_tokens),
                                 ("on_limit", a.on_limit)) if v is not None}
    if budgets:
        changes["budgets"] = budgets
    provs = {}
    for p in a.unavailable or []:
        provs.setdefault(p, {})["available"] = False
    for p in a.available or []:
        provs.setdefault(p, {})["available"] = True
    for p in a.enable or []:
        provs.setdefault(p, {})["enabled"] = True
    for p in a.disable or []:
        provs.setdefault(p, {})["enabled"] = False
    if provs:
        changes["providers"] = provs
    tiers = {}
    for item in a.agent_tier or []:
        agent, _, tier = item.partition("=")
        if tier not in cfg["tiers"]:
            raise OrchError(f"--agent-tier {item} : niveau inconnu ({', '.join(cfg['tiers'])}).")
        tiers[agent] = tier
    if tiers:
        changes["agent_tiers"] = tiers
    if not changes:
        raise OrchError("rien à changer : voir orch.py models set -h.")
    path = routing.save_user_config(changes)
    new_cfg = routing.load_config()  # revalide immédiatement : une configuration invalide est signalée tout de suite
    applied = routing.apply_agent_models(new_cfg)
    out({"saved": str(path), "changes": changes, "agents": applied}, a,
        f"Configuration enregistrée dans {path} : {json.dumps(changes, ensure_ascii=False)}\n" + _apply_text(applied))
    return 0


def _apply_text(r):
    if not r["changed"]:
        return f"Modèle des agents : rien à changer ({r['unchanged']} déjà à jour)."
    verb = "changerait" if r["dry_run"] else "changé"
    lines = [f"Modèle {verb} pour {len(r['changed'])} agent(s) (redémarre Claude Code pour le prendre en compte) :"]
    lines += [f"  {c['agent']:<22} {c['from'] or '—'} → {c['to']}  ({c['tier']})" for c in r["changed"]]
    return "\n".join(lines)


def cmd_mission(a):
    if a.action == "create":
        dept = a.department or (org.department_of(a.agent) if a.agent else None)
        if not dept:
            raise OrchError("direction (--department) ou agent (--agent) requis.")
        model, estimate = a.model, None
        if a.route:
            cfg = routing.load_config()
            d = routing.select(cfg, f"{a.title}. {a.expected}", agent=a.agent)
            routing.record_route(d)
            model, estimate = model or d["model"], {"tokens": d["tokens_estimated"]["total"], "cost": d["cost_estimated"], "route": d["id"]}
        m = missions.create(a.title, a.expected, dept, a.agent, a.owner, a.priority, model, estimate, a.parent, a.by)
        out(m, a, f"Mission créée : {missions.format_line(m)}")
    elif a.action == "status":
        m = missions.transition(a.id, a.status, a.by, a.note, a.result, a.evidence or (), a.agent)
        out(m, a, f"{m['id']} → {missions.LABELS[m['status']]}")
    elif a.action == "message":
        msg = missions.message(a.id, a.sender, a.to, a.kind, a.text, a.context)
        out(msg, a, f"Message {msg['id']} ({msg['kind']}) de {msg['from']} à {msg['to']}")
    elif a.action == "inbox":
        msgs = missions.inbox(a.agent)
        out(msgs, a, "\n".join(f"{m['mission']} · {m['kind']} de {m['from']} : {m['text']}" for m in msgs) or "Aucun message.")
    elif a.action == "show":
        out(missions.get(a.id), a)
    else:
        ms = missions.listing(a.status, a.agent, a.department)
        out(ms, a, "\n".join(missions.format_line(m) for m in ms) or "Aucune mission.")
    return 0


def cmd_integrity(a):
    act = a.action
    if act == "guard":
        return integrity.guard_main()
    if act == "check":
        r = integrity.check()
        text = (f"Agents propriétaires : {r['status']} · {r['ok']} conformes · signature {r['signature']} ({r['signature_detail']})"
                + (f"\nModifiés : {', '.join(r['modified'])}\n→ orch.py integrity restore (sauvegarde des versions modifiées d'abord)" if r["modified"] else "")
                + (f"\nNon installés : {len(r['missing'])}" if r["missing"] else ""))
        out(r, a, text)
        return 1 if r["status"] != "intègre" and a.strict else 0
    if act == "snapshot":
        r = integrity.snapshot()
        out(r, a, f"Copie de référence : {r['copied']} fichiers dans {r['store']}" + (f" ; ignorés car modifiés : {r['skipped_modified']}" if r["skipped_modified"] else ""))
    elif act == "restore":
        r = integrity.restore(a.files or None, a.source)
        out(r, a, f"Restaurés : {r['restored'] or 'aucun'}" + "".join(f"\nÉchec {f} : {why}" for f, why in r["failed"]))
        return 1 if r["failed"] else 0
    elif act == "maintenance":
        m = integrity.maintenance(a.state == "on", a.reason, a.by, a.hours)
        out(m or {}, a, f"Maintenance ouverte jusqu'à {m['expires']}" if m else "Maintenance fermée.")
    elif act == "install-guard":
        r = integrity.install_guard()
        out(r, a, ("Garde-fou ajouté à " if r["added"] else "Garde-fou déjà présent dans ") + r["settings"] + " (redémarrez Claude Code).")
    elif act == "manifest":
        d = integrity.build_manifest(version=a.version, owner=a.owner)
        out({"files": len(d["files"]), "version": d["version"]}, a, f"Manifeste : {len(d['files'])} fichiers propriétaires, version {d['version']}")
    elif act == "sign":
        p = integrity.sign(a.key)
        out({"signature": str(p)}, a, f"Signature écrite : {p}")
    elif act == "verify-manifest":
        r = integrity.verify_manifest_current()
        out(r, a, "Manifeste à jour." if not (r["stale"] or r["removed"]) else
            f"Manifeste périmé : {len(r['stale'])} fichier(s) modifié(s) ou nouveaux, {len(r['removed'])} retiré(s). Régénérez : orch.py integrity manifest --version X.Y.Z\n"
            + "\n".join(r["stale"][:20] + r["removed"][:20]))
        return 1 if r["stale"] or r["removed"] else 0
    elif act == "journal":
        items = integrity.incidents(a.limit)
        out(items, a, "\n".join(f"{i['date']}  {i['event']}  {json.dumps({k: v for k, v in i.items() if k not in ('date', 'event')}, ensure_ascii=False)}" for i in items) or "Journal vide.")
    return 0


def cmd_agent(a):
    if a.action == "new":
        p = integrity.new_agent(a.name, a.description, a.group, a.triggers or "", a.author, tools=a.tools)
        out({"path": str(p)}, a, f"Agent personnalisé créé : {p} — complétez ses responsabilités ; redémarrez Claude Code pour le charger.")
    elif a.action == "import":
        r = integrity.import_agent(a.path, a.source)
        txt = f"{r['agent']} en quarantaine · {len(r['findings'])} signal(aux) suspect(s)"
        txt += "".join(f"\n  ligne {f['line']} · {f['risk']} : {f['excerpt']}" for f in r["findings"][:15])
        if r["collision"]:
            txt += f"\n  {r['collision']}"
        txt += f"\nValider après relecture : orch.py agent approve {r['agent']} --reviewer VOUS" + (" --accept-risks" if r["findings"] else "")
        out(r, a, txt)
    elif a.action == "approve":
        p = integrity.approve_agent(a.name, a.reviewer, a.accept_risks)
        out({"path": str(p)}, a, f"Agent tiers validé et installé : {p}")
    elif a.action == "remove":
        dst = integrity.remove_agent(a.name, a.by)
        out({"backup": str(dst)}, a, f"Agent retiré ; copie conservée : {dst}")
    else:
        cls = integrity.classify_agents()
        out(cls, a, "\n".join(f"{n:<24} {i['category']:<14} {i.get('group') or ''}" for n, i in sorted(cls.items())))
    return 0


def cmd_correction(a):
    act = a.action
    if act == "propose":
        old = pathlib.Path(a.old_file).read_text(encoding="utf-8") if a.old_file else a.old
        new = pathlib.Path(a.new_file).read_text(encoding="utf-8") if a.new_file else a.new
        c = corrections.propose(a.agent, a.problem, a.cause, a.file, old, new, a.author, a.scope, a.test_cmd)
        out(c, a, f"Correction {c['id']} proposée" + (f" — SENSIBLE ({', '.join(c['sensitive'])}) : validation requise" if c["requires_validation"] else "")
            + "\n" + corrections.diff(c))
    elif act == "show":
        c = corrections.get(a.id)
        out(c, a, f"{c['id']} · {c['status']} · agent {c['agent']} · {c['scope']}\nProblème : {c['problem']}\nCause : {c['cause']}\n{corrections.diff(c)}")
    elif act == "modify":
        new = pathlib.Path(a.new_file).read_text(encoding="utf-8") if a.new_file else a.new
        c = corrections.modify(a.id, new, a.by)
        out(c, a, f"{c['id']} modifiée\n{corrections.diff(c)}")
    elif act == "refuse":
        c = corrections.refuse(a.id, a.reason, a.by)
        out(c, a, f"{c['id']} refusée.")
    elif act == "apply":
        c = corrections.apply(a.id, a.by, a.approve, a.test_cmd)
        t = c.get("tests") or {}
        msg = {"appliquee": f"{c['id']} appliquée", "echec_tests": f"{c['id']} : tests en échec, correction retirée (fichier restauré)"}[c["status"]]
        msg += f" · tests : {'réussis' if t.get('passed') else ('échec' if t.get('passed') is False else t.get('note'))}"
        if t.get("tail") and t.get("passed") is False:
            msg += "\n" + "\n".join(t["tail"])
        out(c, a, msg)
        return 0 if c["status"] == "appliquee" else 1
    elif act == "undo":
        c = corrections.undo(a.id, a.by)
        out(c, a, f"{c['id']} annulée.")
    elif act == "versions":
        vs = corrections.versions(a.file)
        out(vs, a, "\n".join(f"{i}  {v['date']}  avant {v['correction']}" for i, v in enumerate(vs)) or "Aucune version.")
    elif act == "restore":
        r = corrections.restore(a.file, a.version, a.by)
        out(r, a, f"Restauré depuis {r['restored_from']} ; état précédent conservé : {r['previous_kept']}")
    else:
        cs = corrections.listing(a.status, a.scope)
        out(cs, a, "\n".join(f"{c['id']}  {c['status']:<12} {c['scope']:<7} {c['agent']:<18} {c['problem'][:70]}" for c in cs) or "Aucune correction.")
    return 0


def cmd_org(a):
    cfg = routing.load_config()
    models = routing.agent_models(cfg, list(org.installed_agents()))
    ch = org.chart(models=models)
    lines = [f"Niveau 1 · CEO : {ch['ceo'] or 'agent ceo non installé'}", f"Niveau 2 · {ch['operations']['label']} : {ch['operations']['holder']}"]
    for d in ch["directions"]:
        lines.append(f"  {d['label']} — chef de service : {d['chef'] or '—'}")
        for ag in d["agents"]:
            m = ag["model"] or {}
            lines.append(f"      {ag['name']:<22} {m.get('tier', ''):<15} {m.get('alias') or ''}")
    lines += [f"Erreur de structure : {e}" for e in ch["errors"]]
    out(ch, a, "\n".join(lines))
    return 1 if ch["errors"] else 0


def cmd_dashboard(a):
    p = dashboard.write(a.out)
    out({"path": str(p)}, a, f"Tableau de bord : {p}")
    return 0


# --- analyseur ---------------------------------------------------------------------------------

def parser():
    p = argparse.ArgumentParser(prog="orch.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--json", action="store_true", help="sortie JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("route", help="choisir le modèle d'une tâche (Agent Modèle IA)")
    r.add_argument("--task", required=True)
    r.add_argument("--agent")
    r.add_argument("--files", nargs="*")
    r.add_argument("--attempts", type=int, default=1)
    r.add_argument("--failures", type=int, default=0)
    r.add_argument("--unavailable", nargs="*", help="fournisseurs en panne")
    r.add_argument("--provider")
    r.add_argument("--model")
    r.add_argument("--no-record", action="store_true")
    r.set_defaults(fn=cmd_route)

    u = sub.add_parser("usage", help="consommation réelle")
    us = u.add_subparsers(dest="action", required=True)
    ur = us.add_parser("record")
    ur.add_argument("--agent", required=True)
    ur.add_argument("--model", required=True)
    ur.add_argument("--provider", default="anthropic")
    ur.add_argument("--tokens-in", type=int, required=True)
    ur.add_argument("--tokens-out", type=int, default=0)
    ur.add_argument("--seconds", type=float)
    ur.add_argument("--attempt", type=int, default=1)
    ur.add_argument("--switched", action="store_true")
    ur.add_argument("--route")
    ur.add_argument("--mission")
    ur.add_argument("--status", default="ok")
    up = us.add_parser("report")
    up.add_argument("--days", type=int, default=30)
    u.set_defaults(fn=cmd_usage)

    m = sub.add_parser("models", help="configuration de l'Agent Modèle IA")
    ms = m.add_subparsers(dest="action", required=True)
    ms.add_parser("show")
    apm = ms.add_parser("apply", help="écrire le modèle de chaque agent (champ model:) d'après la configuration")
    apm.add_argument("--dry-run", action="store_true")
    sy = ms.add_parser("sync")
    sy.add_argument("--provider", default="anthropic")
    st = ms.add_parser("set")
    st.add_argument("--mode", choices=["auto", "manuel", "manual", "hybride", "hybrid"])
    st.add_argument("--provider")
    st.add_argument("--model")
    st.add_argument("--provider-pref")
    st.add_argument("--min-tier")
    st.add_argument("--max-tier")
    st.add_argument("--daily-tokens", type=int)
    st.add_argument("--monthly-tokens", type=int)
    st.add_argument("--monthly-cost", type=float)
    st.add_argument("--per-task-tokens", type=int)
    st.add_argument("--on-limit", choices=["suspend", "warn"])
    st.add_argument("--unavailable", nargs="*")
    st.add_argument("--available", nargs="*")
    st.add_argument("--enable", nargs="*")
    st.add_argument("--disable", nargs="*")
    st.add_argument("--agent-tier", nargs="*", metavar="AGENT=NIVEAU", help="ex. backend=polyvalent git=economique")
    m.set_defaults(fn=cmd_models)

    mi = sub.add_parser("mission", help="missions et messages entre agents")
    mis = mi.add_subparsers(dest="action", required=True)
    c = mis.add_parser("create")
    c.add_argument("--title", required=True)
    c.add_argument("--expected", required=True)
    c.add_argument("--department")
    c.add_argument("--agent")
    c.add_argument("--owner", default="regulateur")
    c.add_argument("--priority", default="normale", choices=missions.PRIORITIES)
    c.add_argument("--model")
    c.add_argument("--route", action="store_true", help="faire choisir le modèle par l'Agent Modèle IA")
    c.add_argument("--parent")
    c.add_argument("--by", default="utilisateur")
    s = mis.add_parser("status")
    s.add_argument("id")
    s.add_argument("status")
    s.add_argument("--by", required=True)
    s.add_argument("--note")
    s.add_argument("--result")
    s.add_argument("--evidence", nargs="*")
    s.add_argument("--agent")
    msg = mis.add_parser("message")
    msg.add_argument("id")
    msg.add_argument("--from", dest="sender", required=True)
    msg.add_argument("--to", required=True)
    msg.add_argument("--kind", required=True, choices=missions.MESSAGE_KINDS)
    msg.add_argument("--text", required=True)
    msg.add_argument("--context")
    ib = mis.add_parser("inbox")
    ib.add_argument("agent")
    sh = mis.add_parser("show")
    sh.add_argument("id")
    ls = mis.add_parser("list")
    ls.add_argument("--status")
    ls.add_argument("--agent")
    ls.add_argument("--department")
    mi.set_defaults(fn=cmd_mission)

    i = sub.add_parser("integrity", help="protection des agents propriétaires")
    iss = i.add_subparsers(dest="action", required=True)
    ck = iss.add_parser("check")
    ck.add_argument("--strict", action="store_true", help="code 1 si altéré")
    iss.add_parser("snapshot")
    rs = iss.add_parser("restore")
    rs.add_argument("files", nargs="*")
    rs.add_argument("--source", help="dossier contenant une copie officielle (archive de release extraite)")
    mt = iss.add_parser("maintenance")
    mt.add_argument("state", choices=["on", "off"])
    mt.add_argument("--reason")
    mt.add_argument("--by")
    mt.add_argument("--hours", type=float, default=integrity.MAINTENANCE_HOURS)
    iss.add_parser("guard")
    iss.add_parser("install-guard")
    mf = iss.add_parser("manifest", help="mainteneur : régénérer le manifeste")
    mf.add_argument("--version")
    mf.add_argument("--owner")
    sg = iss.add_parser("sign", help="mainteneur : signer le manifeste")
    sg.add_argument("--key", required=True)
    iss.add_parser("verify-manifest")
    jn = iss.add_parser("journal")
    jn.add_argument("--limit", type=int, default=50)
    i.set_defaults(fn=cmd_integrity)

    ag = sub.add_parser("agent", help="agents personnalisés et tiers")
    ags = ag.add_subparsers(dest="action", required=True)
    n = ags.add_parser("new")
    n.add_argument("name")
    n.add_argument("--description", required=True)
    n.add_argument("--group", default="core")
    n.add_argument("--triggers")
    n.add_argument("--author", default="utilisateur")
    n.add_argument("--tools", default="Read, Grep, Glob")
    im = ags.add_parser("import")
    im.add_argument("path")
    im.add_argument("--source")
    ap = ags.add_parser("approve")
    ap.add_argument("name")
    ap.add_argument("--reviewer", required=True)
    ap.add_argument("--accept-risks", action="store_true")
    rm = ags.add_parser("remove")
    rm.add_argument("name")
    rm.add_argument("--by", default="utilisateur")
    ags.add_parser("list")
    ag.set_defaults(fn=cmd_agent)

    co = sub.add_parser("correction", help="corrections des agents et du projet")
    cos = co.add_subparsers(dest="action", required=True)
    pr = cos.add_parser("propose")
    pr.add_argument("--agent", required=True)
    pr.add_argument("--problem", required=True)
    pr.add_argument("--cause", required=True)
    pr.add_argument("--file", required=True)
    pr.add_argument("--old")
    pr.add_argument("--new")
    pr.add_argument("--old-file")
    pr.add_argument("--new-file")
    pr.add_argument("--author", required=True)
    pr.add_argument("--scope", default="projet", choices=["projet", "agent"])
    pr.add_argument("--test-cmd")
    for name in ("show",):
        x = cos.add_parser(name)
        x.add_argument("id")
    md = cos.add_parser("modify")
    md.add_argument("id")
    md.add_argument("--new")
    md.add_argument("--new-file")
    md.add_argument("--by", required=True)
    rf = cos.add_parser("refuse")
    rf.add_argument("id")
    rf.add_argument("--reason", required=True)
    rf.add_argument("--by", required=True)
    apl = cos.add_parser("apply")
    apl.add_argument("id")
    apl.add_argument("--by", required=True)
    apl.add_argument("--approve", action="store_true")
    apl.add_argument("--test-cmd")
    ud = cos.add_parser("undo")
    ud.add_argument("id")
    ud.add_argument("--by", required=True)
    vv = cos.add_parser("versions")
    vv.add_argument("file")
    rr = cos.add_parser("restore")
    rr.add_argument("file")
    rr.add_argument("--version", type=int, required=True)
    rr.add_argument("--by", required=True)
    cl = cos.add_parser("list")
    cl.add_argument("--status", choices=corrections.STATUSES)
    cl.add_argument("--scope", choices=["projet", "agent"])
    co.set_defaults(fn=cmd_correction)

    o = sub.add_parser("org", help="organigramme")
    o.set_defaults(fn=cmd_org)
    d = sub.add_parser("dashboard", help="tableau de bord HTML")
    d.add_argument("--out")
    d.set_defaults(fn=cmd_dashboard)
    return p


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # --json accepté n'importe où sur la ligne
    as_json = "--json" in argv
    argv = [x for x in argv if x != "--json"]
    args = parser().parse_args(argv)
    args.json = as_json
    try:
        return args.fn(args) or 0
    except OrchError as e:
        if as_json:
            print(json.dumps({"error": str(e)}, ensure_ascii=False))
        else:
            print(f"Erreur : {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
