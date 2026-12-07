"""Tableau de bord de supervision : page HTML autonome (aucune dépendance, aucun appel réseau).

Lecture seule : la page affiche l'état et donne la commande exacte de chaque action
(appliquer une correction, changer de mode...), qui reste exécutée par l'utilisateur ou le contrôleur.
"""
import html
import json

import corrections
import integrity
import missions
import org
import routing
from common import OrchError, now, read_jsonl, state_dir

E = html.escape


def _safe(fn, default):
    try:
        return fn()
    except (OrchError, OSError, ValueError, KeyError) as e:
        return default if not isinstance(default, dict) else dict(default, error=str(e))


def collect():
    cfg = _safe(routing.load_config, None)
    agents = list(org.installed_agents())
    models = routing.agent_models(cfg, agents) if cfg else {}
    ledger = read_jsonl(routing.ledger())
    data = {
        "generated": now(),
        "config": cfg,
        "chart": org.chart(models=models),
        "missions": missions.listing(),
        "usage": routing.report(30),
        "routes": [r for r in ledger if r.get("type") == "route"][-25:][::-1],
        "runs": [r for r in ledger if r.get("type") == "usage"][-25:][::-1],
        "corrections": corrections.listing(),
        "integrity": _safe(lambda: integrity.check(record=False), {"status": "inconnu", "modified": [], "missing": [], "ok": 0, "signature": "?"}),
        "classes": _safe(integrity.classify_agents, {}),
        "quarantine": [r for r in (_safe(lambda: [json.loads(p.read_text(encoding="utf-8")) for p in state_dir("quarantine").glob("*.report.json")], []))],
        "incidents": integrity.incidents(40)[::-1],
        "history": read_jsonl(state_dir("corrections") / "history.jsonl")[-40:][::-1],
    }
    return data


CSS = """
:root{--bg:#0d1117;--panel:#141a22;--panel2:#1a222d;--line:#263241;--text:#e6edf3;--muted:#8b98a8;
--accent:#5aa9ff;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--violet:#a371f7;--radius:10px;
--mono:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
@media (prefers-color-scheme: light){:root{--bg:#f6f8fa;--panel:#fff;--panel2:#f0f3f6;--line:#d8dee4;--text:#1f2328;--muted:#59636e}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
a{color:var(--accent)}header{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px 24px;border-bottom:1px solid var(--line);background:var(--panel);position:sticky;top:0;z-index:2}
header h1{font-size:16px;margin:0;letter-spacing:.2px}header .meta{color:var(--muted);font-size:12px}
.layout{display:grid;grid-template-columns:220px 1fr;min-height:calc(100vh - 55px)}
nav{border-right:1px solid var(--line);padding:16px 10px;background:var(--panel)}nav a{display:flex;justify-content:space-between;padding:7px 12px;border-radius:7px;color:var(--text);text-decoration:none;margin-bottom:2px}
nav a:hover,nav a.on{background:var(--panel2)}nav a.on{box-shadow:inset 3px 0 0 var(--accent)}nav .n{color:var(--muted);font-variant-numeric:tabular-nums}
main{padding:24px;max-width:1280px}section{display:none}section.on{display:block}
h2{font-size:18px;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 18px}
.kpis{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin-bottom:22px}
.kpi{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:14px}.kpi b{display:block;font-size:22px;font-variant-numeric:tabular-nums}.kpi span{color:var(--muted);font-size:12px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--radius);padding:16px;margin-bottom:14px}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted);font-weight:600;font-size:12px;text-transform:uppercase;letter-spacing:.4px}
td.num{text-align:right;font-variant-numeric:tabular-nums}code,pre{font-family:var(--mono);font-size:12px}pre{background:var(--panel2);padding:10px;border-radius:7px;overflow:auto;margin:8px 0 0}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;border:1px solid var(--line);white-space:nowrap}
.ok{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 40%,transparent)}.warn{color:var(--warn);border-color:color-mix(in srgb,var(--warn) 40%,transparent)}.bad{color:var(--bad);border-color:color-mix(in srgb,var(--bad) 40%,transparent)}.info{color:var(--accent)}.vio{color:var(--violet)}
.org{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}.dir h3{margin:0 0 8px;font-size:14px}.dir ul{list-style:none;margin:0;padding:0}.dir li{display:flex;justify-content:space-between;gap:8px;padding:5px 0;border-top:1px dashed var(--line)}
.dir li:first-child{border-top:0}.top{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:14px}.top .card{flex:1;min-width:240px;margin:0}
.muted{color:var(--muted)}.empty{color:var(--muted);padding:18px;text-align:center;border:1px dashed var(--line);border-radius:var(--radius)}
input[type=search]{background:var(--panel2);border:1px solid var(--line);color:var(--text);border-radius:7px;padding:7px 10px;width:260px}
@media (max-width:860px){.layout{grid-template-columns:1fr}nav{display:flex;overflow:auto;border-right:0;border-bottom:1px solid var(--line)}nav a{white-space:nowrap}}
"""

JS = """
const show=id=>{document.querySelectorAll('section').forEach(s=>s.classList.toggle('on',s.id===id));
document.querySelectorAll('nav a').forEach(a=>a.classList.toggle('on',a.hash==='#'+id));};
addEventListener('hashchange',()=>show(location.hash.slice(1)||'apercu'));show(location.hash.slice(1)||'apercu');
document.querySelectorAll('input[data-filter]').forEach(i=>i.addEventListener('input',()=>{const q=i.value.toLowerCase();
document.querySelectorAll(i.dataset.filter).forEach(el=>el.style.display=el.textContent.toLowerCase().includes(q)?'':'none');}));
"""

STATUS_CLASS = {"en_attente": "muted", "affectee": "info", "en_cours": "info", "en_verification": "vio", "bloquee": "bad",
                "a_corriger": "warn", "validee": "ok", "terminee": "ok", "echouee": "bad"}


def _badge(text, cls=""):
    return f'<span class="badge {cls}">{E(str(text))}</span>'


def _table(headers, rows, empty="Rien à afficher.", cls=""):
    if not rows:
        return f'<div class="empty">{E(empty)}</div>'
    head = "".join(f"<th>{E(h)}</th>" for h in headers)
    return f'<table class="{cls}"><thead><tr>{head}</tr></thead><tbody>' + "".join(rows) + "</tbody></table>"


def _num(v):
    if v is None:
        return "—"
    return f"{v:,.0f}".replace(",", " ") if isinstance(v, (int, float)) and float(v).is_integer() else f"{v:,.4f}".replace(",", " ")


def render(d):
    cfg = d["config"] or {}
    chart = d["chart"]
    ms = d["missions"]
    pending = [c for c in d["corrections"] if c["status"] in ("proposee", "modifiee", "echec_tests")]
    blocked = [m for m in ms if m["status"] == "bloquee"]
    active = [m for m in ms if m["status"] in ("affectee", "en_cours", "en_verification", "a_corriger")]
    tot = d["usage"]["totals"]
    integ = d["integrity"]
    integ_cls = "ok" if integ.get("status") == "intègre" else "bad"
    sections = []

    # Vue d'ensemble
    kpis = [("Agents installés", chart["total"]), ("Missions actives", len(active)), ("Missions bloquées", len(blocked)),
            ("Corrections en attente", len(pending)), ("Jetons aujourd'hui", _num(tot["day_tokens"])),
            ("Jetons ce mois", _num(tot["month_tokens"])), ("Coût du mois ($)", _num(tot["month_cost"])),
            ("Intégrité", integ.get("status", "?"))]
    kp = "".join(f'<div class="kpi"><b>{E(str(v))}</b><span>{E(k)}</span></div>' for k, v in kpis)
    prov = cfg.get("preferences", {}).get("provider", "—")
    budget = cfg.get("budgets", {})
    alerts = []
    if blocked:
        alerts.append(f'{_badge("bloqué", "bad")} {len(blocked)} mission(s) bloquée(s) : ' + ", ".join(E(m["id"]) for m in blocked[:5]))
    if integ.get("modified"):
        alerts.append(f'{_badge("intégrité", "bad")} {len(integ["modified"])} fichier(s) propriétaire(s) modifié(s)')
    if pending:
        alerts.append(f'{_badge("validation", "warn")} {len(pending)} correction(s) à valider')
    sections.append(("apercu", "Vue d'ensemble", None, f"""
      <h2>Vue d'ensemble</h2><p class="sub">Généré le {E(d['generated'])} · lecture seule · régénérer : <code>orch.py dashboard</code></p>
      <div class="kpis">{kp}</div>
      <div class="top"><div class="card"><b>Modèles IA</b><p class="muted">Mode <b>{E(str(cfg.get('mode', '—')))}</b> · fournisseur actif <b>{E(str(prov))}</b></p>
      <p class="muted">Plafonds : jour {E(str(budget.get('daily_tokens') or 'aucun'))} jetons · mois {E(str(budget.get('monthly_cost') or 'aucun'))} $ · au dépassement : {E(str(budget.get('on_limit', '—')))}</p></div>
      <div class="card"><b>Alertes</b>{''.join(f'<p>{a}</p>' for a in alerts) or '<p class="muted">Aucune alerte.</p>'}</div></div>"""))

    # Organigramme
    dirs = []
    for dr in chart["directions"]:
        lis = "".join(
            f'<li><span>{E(a["name"])} {_badge("chef de service", "info") if a["chef"] else ""}</span>'
            f'<span class="muted">{E((a["model"] or {}).get("alias") or "")}</span></li>' for a in dr["agents"])
        dirs.append(f'<div class="card dir"><h3>{E(dr["label"])}</h3><ul>{lis}</ul></div>')
    errs = "".join(f'<p>{_badge("structure", "bad")} {E(e)}</p>' for e in chart["errors"])
    sections.append(("organigramme", "Organigramme", chart["total"], f"""
      <h2>Organigramme</h2><p class="sub">Niveau 1 : {E(chart['ceo'] or 'ceo non installé')} · Niveau 2 : {E(chart['operations']['holder'])} · Niveaux 3 à 5 : directions, chefs de service, agents exécutants</p>
      {errs}<div class="org">{''.join(dirs)}</div>"""))

    # Missions
    rows = [f'<tr><td><code>{E(m["id"])}</code></td><td>{_badge(missions.LABELS[m["status"]], STATUS_CLASS[m["status"]])}</td>'
            f'<td>{E(m["priority"])}</td><td>{E(m["title"])}<div class="muted">{E(m["expected"])}</div></td><td>{E(m["department"])}</td>'
            f'<td>{E(m["agent"] or "—")}</td><td>{E(m.get("model") or "—")}</td><td>{E(m["created"][:16])}</td><td>{E((m.get("ended") or "")[:16])}</td></tr>'
            for m in ms]
    sections.append(("missions", "Missions", len(ms), f"""
      <h2>Missions</h2><p class="sub">Statuts contrôlés ; aucune mission terminée sans résultat ni preuve. <input type="search" placeholder="Filtrer…" data-filter="#missions tbody tr"></p>
      <div class="card">{_table(["Id", "Statut", "Priorité", "Mission / résultat attendu", "Direction", "Agent", "Modèle", "Créée", "Fin"], rows, "Aucune mission : orch.py mission create …")}</div>"""))

    # Modèles IA (espace de configuration)
    mrows = []
    for pname, p in (cfg.get("providers") or {}).items():
        for m in p.get("models", []):
            mrows.append(f'<tr><td>{E(p.get("label", pname))} {_badge("actif", "ok") if p.get("enabled") else _badge("désactivé", "muted")}</td>'
                         f'<td><code>{E(m["id"])}</code></td><td>{E(m["tier"])}</td><td class="num">{_num(m.get("context_tokens"))}</td>'
                         f'<td class="num">{_num(m.get("price_in"))} / {_num(m.get("price_out"))}</td><td>{E(m.get("claude_code_alias") or "—")}</td></tr>')
        if not p.get("models"):
            mrows.append(f'<tr><td>{E(p.get("label", pname))} {_badge("désactivé", "muted") if not p.get("enabled") else ""}</td><td colspan="5" class="muted">{E(p.get("note") or "aucun modèle déclaré")}</td></tr>')
    rrows = [f'<tr><td>{E(r["date"][:16])}</td><td>{E(r.get("agent") or "—")}</td><td><code>{E(r["model"])}</code><div class="muted">{E(r["tier"])}</div></td>'
             f'<td>{E(r["justification"])}</td><td class="num">{_num(r["tokens_estimated"]["total"])}</td><td class="num">{_num(r.get("cost_estimated"))}</td>'
             f'<td>{_badge(r["budget"]["status"], "ok" if r["budget"]["status"] == "autorisée" else "bad")}</td></tr>' for r in d["routes"]]
    sections.append(("modeles", "Modèles IA", len(d["routes"]), f"""
      <h2>Agent Modèle IA</h2><p class="sub">Configuration : <code>.claude/models.json</code> (surcharge) · source des tarifs : {E(str((cfg.get('providers') or {}).get('anthropic', {}).get('prices_source')))}</p>
      <div class="card"><b>Changer le fonctionnement</b><pre>orch.py models set --mode auto|manuel|hybride
orch.py models set --mode manuel --provider anthropic --model &lt;identifiant&gt;
orch.py models set --min-tier polyvalent --max-tier programmation --provider-pref anthropic
orch.py models set --daily-tokens 2000000 --monthly-cost 50 --on-limit suspend
orch.py models set --unavailable openai        # fournisseur en panne : remplacement automatique
orch.py models sync --provider anthropic        # identifiants réellement acceptés par l'API</pre></div>
      <div class="card"><b>Modèles déclarés</b>{_table(["Fournisseur", "Identifiant API", "Niveau", "Contexte", "$ / M jetons (entrée / sortie)", "Claude Code"], mrows)}</div>
      <div class="card"><b>Dernières décisions de routage</b>{_table(["Date", "Agent", "Modèle", "Justification", "Jetons estimés", "Coût estimé $", "Budget"], rrows, "Aucune décision : orch.py route --task …")}</div>"""))

    # Consommation
    arows = []
    for name, a in sorted(d["usage"]["agents"].items(), key=lambda kv: -kv[1]["tokens"]):
        rec = chart_model(chart, name)
        arows.append(f'<tr><td>{E(name)}</td><td>{E(", ".join(a["models"]))}</td><td>{E(rec)}</td><td class="num">{a["runs"]}</td>'
                     f'<td class="num">{_num(a["estimated"] or None)}</td><td class="num">{_num(a["tokens"])}</td><td class="num">{_num(a["cost"])}</td>'
                     f'<td class="num">{_num(round(a["seconds"], 1))}</td><td class="num">{a["attempts"]}</td><td class="num">{a["switches"]}</td></tr>')
    urows = [f'<tr><td>{E(r["date"][:16])}</td><td>{E(r.get("agent") or "—")}</td><td><code>{E(r["model"])}</code></td><td class="num">{_num(r["tokens_in"])}</td>'
             f'<td class="num">{_num(r["tokens_out"])}</td><td class="num">{_num(r.get("cost"))}</td><td class="num">{_num(r.get("seconds"))}</td><td>{E(r.get("status"))}</td></tr>' for r in d["runs"]]
    sections.append(("conso", "Consommation", d["usage"]["runs"], f"""
      <h2>Consommation et coûts</h2><p class="sub">30 derniers jours · relevés enregistrés par <code>orch.py usage record</code> après chaque exécution</p>
      <div class="card">{_table(["Agent", "Modèles utilisés", "Modèle recommandé", "Exécutions", "Jetons estimés", "Jetons consommés", "Coût réel $", "Durée s", "Tentatives", "Changements de modèle"], arows, "Aucune consommation enregistrée.")}</div>
      <div class="card"><b>Historique des utilisations</b>{_table(["Date", "Agent", "Modèle", "Entrée", "Sortie", "Coût $", "Durée s", "Statut"], urows)}</div>"""))

    # Corrections (espace de validation)
    crow = []
    for c in d["corrections"][::-1]:
        actions = ""
        if c["status"] in ("proposee", "modifiee", "echec_tests"):
            appr = " --approve" if c["requires_validation"] else ""
            actions = (f'<pre>orch.py correction show {E(c["id"])}\norch.py correction apply {E(c["id"])}{appr} --by VOUS --test-cmd "…"\n'
                       f'orch.py correction refuse {E(c["id"])} --reason "…" --by VOUS</pre>')
        elif c["status"] == "appliquee":
            actions = f'<pre>orch.py correction undo {E(c["id"])} --by VOUS</pre>'
        tests = c.get("tests") or {}
        tcls = "ok" if tests.get("passed") else ("bad" if tests.get("passed") is False else "muted")
        crow.append(f'<tr><td><code>{E(c["id"])}</code><div class="muted">{E(c["date"][:16])}</div></td><td>{E(c["agent"])}<div class="muted">{E(c["scope"])}</div></td>'
                    f'<td>{E(c["problem"])}<div class="muted">cause : {E(c["cause"])}</div></td><td><code>{E(c["file"])}</code></td><td>{E(c["author"])}</td>'
                    f'<td>{_badge(c["status"], "warn" if c["status"] in ("proposee", "modifiee") else ("ok" if c["status"] == "appliquee" else "muted"))}'
                    f'{"<div>" + _badge("sensible", "bad") + "</div>" if c["requires_validation"] else ""}</td>'
                    f'<td>{_badge("tests " + ("ok" if tests.get("passed") else ("échec" if tests.get("passed") is False else "—")), tcls)}</td>'
                    f'<td><pre>{E(corrections.diff(c))}</pre>{actions}</td></tr>')
    sections.append(("corrections", "Corrections", len(pending), f"""
      <h2>Corrections et améliorations</h2><p class="sub">Projet et agents séparés (colonne portée). Une correction sensible attend --approve ; un agent propriétaire exige une maintenance autorisée.</p>
      <div class="card">{_table(["Id", "Agent / portée", "Problème", "Fichier", "Auteur", "Statut", "Tests", "Avant / après · actions"], crow, "Aucune correction.")}</div>"""))

    # Agents
    cls_label = {"proprietaire": ("propriétaire protégé", "info"), "personnalise": ("personnalisé", "ok"), "tiers": ("tiers", "warn")}
    agrows = [f'<tr><td>{E(n)}</td><td>{_badge(*cls_label.get(i["category"], (i["category"], "")))}</td><td>{E(i.get("group") or "—")}</td>'
              f'<td>{E(i.get("description", "")[:160])}</td><td>{E(i.get("author") or i.get("source") or "propriétaire")}</td></tr>'
              for n, i in sorted(d["classes"].items()) if isinstance(i, dict) and "category" in i]
    qrows = [f'<tr><td>{E(q["agent"])}</td><td>{E(q["source"])}</td><td>{_badge(q["status"], "warn" if q["status"] == "en_quarantaine" else "ok")}</td>'
             f'<td>{len(q["findings"])} signal(aux){"<pre>" + E(chr(10).join(f["risk"] + " · ligne " + str(f["line"]) for f in q["findings"][:8])) + "</pre>" if q["findings"] else ""}</td></tr>'
             for q in d["quarantine"]]
    sections.append(("agents", "Agents", len(agrows), f"""
      <h2>Agents propriétaires, personnalisés et tiers</h2><p class="sub"><input type="search" placeholder="Filtrer…" data-filter="#agents tbody tr"></p>
      <div class="card"><pre>orch.py agent new mon-agent --description "…" --group core --triggers "…"
orch.py agent import chemin/agent.md --source https://…    # quarantaine + analyse
orch.py agent approve nom --reviewer VOUS                     # après relecture du rapport
orch.py agent remove nom                                      # personnalisés et tiers seulement, avec sauvegarde</pre></div>
      <div class="card">{_table(["Agent", "Catégorie", "Groupe", "Rôle", "Auteur / source"], agrows)}</div>
      <div class="card"><b>Quarantaine</b>{_table(["Agent", "Source", "Statut", "Analyse"], qrows, "Aucun agent tiers en attente.")}</div>"""))

    # Intégrité et historique
    irows = [f'<tr><td>{E(i["date"][:19])}</td><td>{_badge(i["event"], "bad" if "bloquee" in i["event"] or "detectee" in i["event"] or "refusee" in i["event"] else "muted")}</td>'
             f'<td><code>{E(json.dumps({k: v for k, v in i.items() if k not in ("date", "event")}, ensure_ascii=False)[:300])}</code></td></tr>' for i in d["incidents"]]
    hrows = [f'<tr><td>{E(h["date"][:19])}</td><td>{E(h["event"])}</td><td>{E(h.get("agent") or "")}</td><td><code>{E(str(h.get("file") or ""))}</code></td><td>{E(h.get("author") or h.get("by") or "")}</td></tr>' for h in d["history"]]
    mod = "".join(f"<li><code>{E(f)}</code></li>" for f in integ.get("modified", []))
    sections.append(("integrite", "Intégrité et historique", len(d["incidents"]), f"""
      <h2>Intégrité et historique</h2>
      <div class="top"><div class="card"><b>État</b><p>{_badge(integ.get('status', '?'), integ_cls)} {integ.get('ok', 0)} fichiers conformes · signature : {E(str(integ.get('signature')))}</p>
      {('<ul>' + mod + '</ul><pre>orch.py integrity restore</pre>') if mod else ''}</div>
      <div class="card"><b>Commandes</b><pre>orch.py integrity check
orch.py integrity snapshot
orch.py integrity install-guard</pre></div></div>
      <div class="card"><b>Journal de protection</b>{_table(["Date", "Événement", "Détails"], irows, "Aucun événement.")}</div>
      <div class="card"><b>Historique des corrections</b>{_table(["Date", "Événement", "Agent", "Fichier", "Auteur"], hrows, "Aucune opération.")}</div>"""))

    nav = "".join(f'<a href="#{sid}">{E(label)}<span class="n">{"" if n is None else n}</span></a>' for sid, label, n, _ in sections)
    body = "".join(f'<section id="{sid}">{content}</section>' for sid, _, _, content in sections)
    return (f'<!DOCTYPE html><html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Supervision des agents</title><style>{CSS}</style></head><body>'
            f'<header><h1>Supervision des agents</h1><span class="meta">{E(d["generated"])} · {chart["total"]} agents · intégrité {E(integ.get("status", "?"))}</span></header>'
            f'<div class="layout"><nav aria-label="Sections">{nav}</nav><main>{body}</main></div><script>{JS}</script></body></html>')


def chart_model(chart, name):
    for dr in chart["directions"]:
        for a in dr["agents"]:
            if a["name"] == name and a.get("model"):
                return a["model"].get("model") or "—"
    return "—"


def write(out=None):
    path = out or (state_dir() / "dashboard.html")
    data = collect()
    html_text = render(data)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html_text)
    return path
