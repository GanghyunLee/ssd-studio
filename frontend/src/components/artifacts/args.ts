/**
 * Argument text <-> `string[]` for artifact arguments.
 *
 * Shell-like but Windows-friendly: whitespace separates arguments, single quotes group literally,
 * double quotes group with `\"` and `\\` as the only escapes. Backslashes anywhere else are kept
 * as typed, so Windows paths (`C:\tools\x.exe`) need no escaping.
 */
export function splitArgs(text: string): string[] {
  const args: string[] = [];
  let current = "";
  let started = false;
  let quote: "'" | '"' | null = null;

  for (let index = 0; index < text.length; index += 1) {
    const char = text[index] as string;
    if (quote === "'") {
      if (char === "'") quote = null;
      else current += char;
      continue;
    }
    if (quote === '"') {
      const next = text[index + 1];
      if (char === "\\" && (next === '"' || next === "\\")) {
        current += next;
        index += 1;
      } else if (char === '"') {
        quote = null;
      } else {
        current += char;
      }
      continue;
    }
    if (/\s/.test(char)) {
      if (started) args.push(current);
      current = "";
      started = false;
      continue;
    }
    started = true;
    if (char === "'" || char === '"') quote = char;
    else current += char;
  }
  // An unterminated quote keeps what was typed.
  if (started) args.push(current);
  return args;
}

/** Inverse of `splitArgs`: quotes arguments that are empty or contain whitespace or quotes. */
export function joinArgs(args: readonly string[]): string {
  return args.map(quoteArg).join(" ");
}

function quoteArg(arg: string): string {
  if (arg !== "" && !/[\s"']/.test(arg)) return arg;
  let quoted = "";
  for (let index = 0; index < arg.length; index += 1) {
    const char = arg[index] as string;
    const next = arg[index + 1];
    if (char === '"') quoted += '\\"';
    // A backslash only needs escaping where `splitArgs` would read it as an escape.
    else if (char === "\\" && (next === undefined || next === '"' || next === "\\")) quoted += "\\\\";
    else quoted += char;
  }
  return `"${quoted}"`;
}
