---
name: orchestration
description: Organisation des agents en entreprise (CEO, opérations, directions, chefs de service) et ses outils — choix du modèle IA par tâche, jetons, coûts et budgets, missions suivies avec preuves, messages entre agents, protection des agents propriétaires, agents personnalisés et tiers, corrections validées, tableau de bord. Utiliser pour planifier, router, suivre, protéger ou corriger.
argument-hint: [route|mission|models|usage|agent|correction|integrity|org|dashboard] ...
---

# Orchestration des agents

Un seul outil, bibliothèque standard Python 3 uniquement :
`python3 .claude/skills/orchestration/scripts/orch.py <commande>` (`skills/orchestration/scripts/` dans le dépôt de la bibliothèque ; `python` ou `py` sous Windows). `--json` partout pour une sortie lisible par machine. Sans Python : dis-le et propose de l'installer ; ne simule pas les résultats.

L'état vit dans `.claude/orchestration/` du projet (missions, consommation, corrections, journal de protection, sauvegardes) ; la configuration utilisateur dans `.claude/models.json` et `.claude/org.json`. Ni l'un ni l'autre n'est écrasé par une mise à jour de la bibliothèque.

## Quand l'utiliser

| Situation | Commandes |
|---|---|
| Tâche qui mobilise 3 agents ou plus, ou objectif global | agent `ceo` → `mission create … --route` pour chaque mission → `mission status` au fil de l'eau |
| Modèle des agents | automatique : chaque agent a son champ `model:`, appliqué par Claude Code. Changer : `models set --agent-tier <agent>=<niveau>` ou `--mode …` (réécrit les `model:`), `models apply [--dry-run]` pour réappliquer |
| Tâche inhabituelle, échecs répétés, budget | `route --task "<résumé>" --agent <nom> [--attempts N --failures N]` → passer l'alias affiché au paramètre `model` du lancement |
| Après chaque exécution d'agent | `usage record --agent … --model … --tokens-in … --tokens-out … --seconds … --route R-…` (chiffres du résultat du sous-agent) |
| Budget ou plafond | `models set --daily-tokens … --monthly-cost … --on-limit suspend` ; `route` sort en code 3 si la tâche doit être suspendue |
| Erreur d'un agent constatée | `correction propose …` → montrer le diff → `correction apply … [--approve] --test-cmd "<tests du projet>"` |
| Créer ou importer un agent | `agent new …` (personnalisé) ; `agent import …` puis `agent approve …` (tiers, après quarantaine) |
| Vérifier les agents livrés | `integrity check` ; `integrity restore` si un fichier propriétaire a été modifié |
| Vue d'ensemble | `org`, `dashboard` (page HTML dans `.claude/orchestration/dashboard.html`) |

## Règles

- **Missions** : statuts En attente, Affectée, En cours, En vérification, Bloquée, À corriger, Validée, Terminée, Échouée. Passer en vérification, validée ou terminée exige `--result` **et** `--evidence fichier:…|test:…|commit:…|url:…|rapport:…`. L'agent exécutant ne valide pas son propre travail.
- **Messages** : `mission message <id> --from A --to B --kind aide|erreur|amelioration|relais|blocage|resultat|info --text …` ; un message `blocage` passe la mission en Bloquée. Les agents ne s'appellent pas entre eux : le contrôleur lit `mission inbox <agent>` et relaie.
- **Modèles** : jamais le modèle de dernier recours par défaut ; jamais de dépassement de budget silencieux ; tarifs avec leur source, sinon « non renseigné ».
- **Protection** : un fichier propriétaire (listé dans `owner/manifest.json`) ne se modifie qu'en maintenance autorisée (`integrity maintenance on --reason … --by …`, limitée dans le temps et journalisée). Le garde-fou `integrity install-guard` bloque les modifications dans Claude Code. Aucune réaction destructive : on bloque, on journalise, on restaure depuis une copie vérifiée après sauvegarde de la version modifiée.
- **Corrections** : sensibles (agent, fichier protégé, secrets, migrations, CI, déploiement, permissions) → `--approve` après lecture du diff. Tests en échec → correction retirée automatiquement. Historique dans `.claude/orchestration/corrections/history.jsonl`.

Détails de l'organisation, des niveaux de risque et du cycle de correction : standard `organisation`.
