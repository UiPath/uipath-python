// Shared plain-text location and label formatting for Pull request review's GitHub output and coordinator UI reports.

export function formatFindingLocation(file: string, startLine: number | null, line: number | null): string {
  if (line === null) return file;
  return startLine !== null && startLine < line ? `${file}:${startLine}-${line}` : `${file}:${line}`;
}

export function capitalizeWord(word: string): string {
  return word ? `${word[0]?.toUpperCase() ?? ""}${word.slice(1)}` : "";
}
