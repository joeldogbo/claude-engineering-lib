# Organisation des agents, gouvernance et amélioration continue

S'applique à tous les agents et au contrôleur. Outils : skill `orchestration` (`orch.py`). Ce standard complète le [protocole commun](agent-protocol.md) sans en lever aucune règle.

## 1. Organigramme

| Niveau | Rôle | Qui |
|---|---|---|
| 1 — Direction générale | objectifs, priorités, arbitrages, rapport de direction | agent `ceo` |
| 2 — Direction des opérations | décompose, attribue, lance, suit, détecte les blocages, remonte les problèmes | le régulateur (hook) et la session principale, inchangés |
| 3 — Directions | regroupent les agents par discipline | `skills/orchestration/config/org.json` |
| 4 — Chefs de service | reçoivent la mission, la découpent, vérifient les livrables, rendent compte | un agent existant de chaque direction (souvent un N1) |
| 5 — Agents exécutants | réalisent la mission et livrent un résultat vérifiable | tous les agents |

- **Pas de hiérarchie artificielle.** Les directions ne sont pas des agents : elles regroupent ceux qui existent. Une demande d'une seule discipline va directement à l'agent concerné, sans CEO ni chef de service.
- Le CEO intervient pour un objectif global, plusieurs chantiers ou un arbitrage. Il planifie ; il ne lance personne.
- Chaque agent garde sa **fiche de responsabilité** : son fichier (`description`, mission, limites), ses outils autorisés (`tools:` = permissions réellement appliquées par Claude Code) et son modèle (niveau dans `models.json` → `agent_tiers`).
- Les directions s'adaptent au projet : vides si aucun agent installé, surchargeables dans `.claude/org.json`, et un agent personnalisé s'y rattache avec `direction:`.

## 2. Missions et communication

Toute tâche suivie (3 agents ou plus, ou demandée par le CEO) est une mission : identifiant, responsable, direction, agent exécutant, priorité, modèle affecté, estimation, statut, dates de création et de fin, résultat attendu.

```
En attente → Affectée → En cours → En vérification → Validée → Terminée
                 ↘ Bloquée ↗            ↘ À corriger → En cours
                         (toute étape) → Échouée → En attente
```

- **Aucune mission terminée sans résultat vérifiable** : `--result` et une preuve `fichier:`, `test:`, `commit:`, `url:` ou `rapport:`. Bloquée, À corriger et Échouée exigent une explication.
- **Validation par un autre que l'exécutant** : chef de service, contrôleur ou utilisateur.
- **Messages structurés** entre agents, rattachés à la mission : `resultat`, `aide`, `erreur`, `amelioration`, `relais` (tâche inachevée transmise avec son contexte), `blocage`, `info`. Le contrôleur les relaie : un agent ne lance jamais un autre agent.
- Le relais de fin de travail (protocole, section 6) reste obligatoire ; la mission en garde la trace.

## 3. Modèles IA

- Chaque agent déclare son modèle (`model:`), appliqué nativement par Claude Code à chaque lancement ; `orch.py models apply` le réécrit d'après `.claude/models.json`. Le champ n'entre pas dans l'empreinte d'intégrité.
- Pour une tâche hors norme, l'Agent Modèle IA (`ai-model-manager`, `orch.py route`) choisit le modèle d'après la tâche, le niveau minimal de l'agent, les échecs précédents, les préférences et la disponibilité des fournisseurs.
- **Modes** : automatique (le système choisit), manuel (l'utilisateur impose fournisseur et modèle), hybride (l'utilisateur borne les niveaux et le fournisseur, le système optimise).
- **Dernier recours** : jamais par défaut, seulement après plusieurs tentatives en échec au niveau haut de gamme.
- **Budgets** : plafonds par tâche, par jour, par mois (jetons ou coût). Au dépassement : tâche suspendue et utilisateur prévenu — jamais de dépassement silencieux.
- **Aucun identifiant ni tarif en dur dans le code** : configuration, vérifiée avec `orch.py models sync` ; tarifs avec leur source et leur date.

## 4. Niveaux de risque des actions

| Niveau | Exemples | Règle |
|---|---|---|
| Ordinaire | lire, analyser, modifier du code applicatif couvert par des tests, écrire de la documentation | selon les outils autorisés de l'agent |
| Sensible | dépendances, configuration non productive, correction d'un agent personnalisé, fichiers `.env.example`, CI, import d'un agent tiers | **validation humaine** avant exécution |
| Critique | suppression de données, migration de base, permissions, configuration ou déploiement de production, secrets, modification d'un agent protégé | **confirmation explicite, sauvegarde préalable, journalisation** ; jamais enchaîné automatiquement |

Aucun rapport, journal ni message ne contient de clé d'API, de secret ou de donnée personnelle (masquage automatique dans les journaux de `orch.py`, vigilance de chaque agent ailleurs).

## 5. Agents propriétaires, personnalisés et tiers

| Catégorie | Identification | Droits |
|---|---|---|
| Propriétaires protégés | listés dans `skills/orchestration/owner/manifest.json` (SHA-256), manifeste signable par clé SSH du propriétaire | utilisables partout ; modifiés seulement en maintenance autorisée ; non supprimables |
| Personnalisés | `origin: custom` dans le frontmatter (`orch.py agent new`) | librement modifiables et supprimables par leur propriétaire |
| Tiers | `origin: third-party`, `source:`, `reviewed_by:` | importés en quarantaine, analysés (injection de consignes, exfiltration, secrets, commandes destructives, caractères invisibles), installés seulement après validation nommée |

Tentative de modification non autorisée d'un fichier propriétaire : **détecter** (`integrity check`, garde-fou), **bloquer** (garde-fou PreToolUse), **signaler** à l'utilisateur, **journaliser** (`.claude/orchestration/integrity/journal.jsonl`), **restaurer si nécessaire** depuis une copie vérifiée, après sauvegarde de la version modifiée. **Interdit absolu** : supprimer ou altérer le projet de l'utilisateur, détruire un fichier, saboter ou lancer une commande destructive en réaction.

Limite assumée : quiconque a les fichiers sur sa machine peut les modifier hors de Claude Code. La protection **détecte** et **restaure** ; elle n'empêche pas physiquement. Pour adapter un agent propriétaire, on crée un agent personnalisé qui le complète.

## 6. Correction et amélioration continue

1. Identifier l'agent, le problème, la cause probable, les fichiers ou instructions concernés.
2. `orch.py correction propose` (portée `projet` ou `agent`) : avant/après, auteur, commande de test.
3. Présenter le diff (`correction show`). Sensible → attendre la validation (`--approve`). Agent propriétaire → maintenance autorisée en plus.
4. `correction apply` : sauvegarde, application, tests. Tests en échec → correction retirée automatiquement, statut `echec_tests`.
5. Vérifier l'absence de régression (suite de tests complète du projet, pas seulement le test ciblé).
6. Actions disponibles : proposer, appliquer, refuser, modifier, annuler (`undo`), restaurer une version antérieure (`versions` / `restore`).
7. Tout est historisé (date, agent, problème, correction, auteur, fichiers, tests, validation) ; les corrections d'agents et de projet se distinguent par la portée.
