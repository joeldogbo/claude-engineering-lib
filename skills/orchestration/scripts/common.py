"""Outils partagés de l'orchestration : chemins, lecture/écriture atomiques, journaux, masquage des secrets.

Bibliothèque standard uniquement : aucun paquet à installer.
"""
import datetime as _dt
import json
import os
import pathlib
import re
import secrets
import tempfile

SCRIPTS = pathlib.Path(__file__).resolve().parent
SKILL = SCRIPTS.parent


def lib_root():
    """Racine de la bibliothèque : le dépôt source, ou le dossier .claude/ d'un projet où elle est installée."""
    return pathlib.Path(os.environ.get("ORCH_LIB") or SKILL.parent.parent).resolve()


def project_claude():
    """Dossier .claude/ du projet courant (là où vivent la configuration utilisateur et l'état)."""
    return pathlib.Path(os.environ.get("ORCH_PROJECT") or pathlib.Path.cwd() / ".claude").resolve()


def state_dir(*parts):
    base = pathlib.Path(os.environ.get("ORCH_STATE") or project_claude() / "orchestration").resolve()
    path = base.joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def now():
    return _dt.datetime.now(_dt.timezone.utc).astimezone().isoformat(timespec="seconds")


def today():
    return _dt.date.today().isoformat()


def new_id(prefix):
    return f"{prefix}-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"


def read_json(path, default=None):
    path = pathlib.Path(path)
    if not path.is_file():
        return default
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def write_json(path, data):
    """Écriture atomique : fichier temporaire à côté puis remplacement, jamais de fichier tronqué."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def append_jsonl(path, record):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(redact(record), ensure_ascii=False) + "\n")


def read_jsonl(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return []
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # ligne abîmée : ignorée, jamais bloquante
    return out


# Jetons d'API, clés privées, mots de passe en clair : jamais dans un journal ni un rapport.
_SECRET = re.compile(
    r"(sk-ant-[A-Za-z0-9_\-]{8,}|sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
    r"|(?i:(?:api[_-]?key|secret|password|passwd|token)\s*[=:]\s*)[^\s'\"]{6,})")


def redact(value):
    if isinstance(value, str):
        return _SECRET.sub("[secret masqué]", value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


def deep_merge(base, override):
    out = dict(base)
    for k, v in (override or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def normalized_bytes(path):
    """Contenu avec fins de ligne LF : une même version a la même empreinte sous Windows (CRLF) et ailleurs."""
    data = pathlib.Path(path).read_bytes()
    return data.replace(b"\r\n", b"\n")


def frontmatter(path):
    """Champs simples `clé: valeur` du frontmatter YAML d'un agent ou d'un skill."""
    fields = {}
    try:
        lines = pathlib.Path(path).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return fields
    if not lines or lines[0].strip() != "---":
        return fields
    for line in lines[1:40]:
        if line.strip() == "---":
            break
        if ":" in line and not line.startswith((" ", "\t")):
            k, v = line.split(":", 1)
            fields[k.strip()] = v.strip()
    return fields


def emit(data, as_json):
    if as_json:
        print(json.dumps(redact(data), ensure_ascii=False, indent=2))
        return True
    return False


class OrchError(Exception):
    """Erreur attendue : message clair pour l'utilisateur, code de sortie 1."""
