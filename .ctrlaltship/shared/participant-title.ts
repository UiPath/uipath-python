/** "Correctness reviewer": the name a participant goes by in the Flow and in reports. */
export function participantTitle(id: string, kind: string): string {
  const name = id.replaceAll(/[-_]/g, " ");
  return `${name.charAt(0).toUpperCase()}${name.slice(1)} ${kind}`;
}
