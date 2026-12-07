"""Organigramme : CEO → opérations (régulateur) → directions → chefs de service → agents exécutants.

Les directions ne créent aucun agent : elles regroupent les agents existants. Une direction dont aucun
agent n'est installé n'apparaît pas (adaptation au projet) ; un agent personnalisé se rattache avec
`direction:` dans son frontmatter, sinon il va dans « Agents personnalisés ».
"""
import pathlib

from common import OrchError, SKILL, deep_merge, frontmatter, lib_root, project_claude, read_json


def load_org():
    base = read_json(SKILL / "config" / "org.json")
    user = read_json(project_claude() / "org.json", {}) or {}
    return deep_merge(base, user)


def installed_agents(root=None):
    d = pathlib.Path(root or lib_root()) / "agents"
    return {p.stem: frontmatter(p) for p in sorted(d.glob("*.md"))} if d.is_dir() else {}


def validate(org, agents):
    """Erreurs de structure : agent dans deux directions, chef hors de sa direction, CEO inconnu."""
    errors, seen = [], {}
    for key, d in org["directions"].items():
        if d.get("chef") and d["chef"] not in d.get("agents", []):
            errors.append(f"{key} : le chef {d['chef']} n'est pas dans ses agents")
        for a in d.get("agents", []):
            if a in seen:
                errors.append(f"{a} est dans {seen[a]} et {key}")
            seen[a] = key
    return errors, seen


def chart(root=None, models=None):
    org = load_org()
    agents = installed_agents(root)
    errors, seen = validate(org, agents)
    directions = []
    for key, d in org["directions"].items():
        members = [a for a in d.get("agents", []) if a in agents]
        extra = [a for a, fm in agents.items() if fm.get("direction") == key and a not in seen]
        members += extra
        if not members:
            continue
        chef = d.get("chef") if d.get("chef") in members else members[0]
        directions.append({"key": key, "label": d["label"], "chef": chef,
                           "agents": [{"name": a, "chef": a == chef, "description": agents[a].get("description", ""),
                                       "tools": agents[a].get("tools", ""), "origin": agents[a].get("origin", "owner"),
                                       "model": (models or {}).get(a)} for a in members]})
    placed = {a["name"] for d in directions for a in d["agents"]} | {org.get("ceo")}
    orphans = [a for a in agents if a not in placed]
    if orphans:
        directions.append({"key": "personnalises", "label": "Agents personnalisés et tiers", "chef": None,
                           "agents": [{"name": a, "chef": False, "description": agents[a].get("description", ""),
                                       "tools": agents[a].get("tools", ""), "origin": agents[a].get("origin", "custom"),
                                       "model": (models or {}).get(a)} for a in orphans]})
    return {"ceo": org.get("ceo") if org.get("ceo") in agents else None, "operations": org["operations"],
            "directions": directions, "errors": errors, "total": len(agents)}


def department_of(agent):
    org = load_org()
    for key, d in org["directions"].items():
        if agent in d.get("agents", []):
            return key
    fm = installed_agents().get(agent)
    if fm is None:
        raise OrchError(f"agent non installé : {agent}.")
    return fm.get("direction") or "personnalises"
