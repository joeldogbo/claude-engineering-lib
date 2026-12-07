// Lit .claude/hooks/regulator.last, que le régulateur (.claude/hooks/regulator) réécrit à chaque
// prompt : un nom d'agent retenu par ligne, fichier vide quand aucun agent n'est retenu.
export const parseRetained = (text: string): string[] =>
  text
    .split(/\r?\n/)
    .map(line => line.trim())
    .filter(line => /^[a-z0-9-]+$/.test(line))

// Texte de la ligne d'état : les agents au travail d'abord, puis ceux que le régulateur a retenus.
// `skipped` : le tour est fini et aucun agent n'a été lancé alors que le régulateur en avait retenu.
export const statusText = (retained: readonly string[], running: readonly string[], skipped = false): string | undefined => {
  if (running.length) return `▶ Agents au travail : ${running.join(', ')}`
  if (retained.length && skipped) return `⚠ Agents retenus non lancés : ${retained.join(', ')} — écris « lance les agents retenus »`
  if (retained.length) return `◆ Agents retenus : ${retained.join(', ')}`
  return undefined
}
