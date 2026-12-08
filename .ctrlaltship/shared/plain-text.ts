// Shared plain-language text helpers for coordinator-facing workflow reports, tables, and Backlog descriptions.

export function stripMarkdownCode(text: string): string {
  return text
    .replace(/`{3,}[^\n]*\n[\s\S]*?`{3,}/g, "")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

/** Describe a repository path pattern in plain language without raw glob wildcards or code syntax. */
export function describePlainFileScope(scopeGlob: string): string {
  const cleaned = stripMarkdownCode(scopeGlob)
    .replace(/\/\*\*\/\*.*$/, "")
    .replace(/\/\*\*$/, "")
    .replace(/\/\*+[^/]*$/, "")
    .replace(/[*?[\]{}]+/g, "")
    .replace(/\/+/g, "/")
    .replace(/^\/|\/$/g, "")
    .trim();
  return cleaned ? `Files under ${cleaned}` : "Matching repository files";
}
