/** Path helpers shared by forms that take pasted paths. */

/**
 * Trims a pasted path and removes one pair of surrounding quotes (Windows "경로로 복사" adds
 * double quotes).
 */
export function cleanPath(value: string): string {
  const trimmed = value.trim();
  const match = /^(["'])(.*)\1$/.exec(trimmed);
  return (match ? (match[2] as string) : trimmed).trim();
}

/** Last path segment (either separator). */
export function basename(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, "");
  const index = Math.max(trimmed.lastIndexOf("/"), trimmed.lastIndexOf("\\"));
  return index === -1 ? trimmed : trimmed.slice(index + 1);
}
