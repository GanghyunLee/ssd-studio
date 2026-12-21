import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import c from "highlight.js/lib/languages/c";
import cmake from "highlight.js/lib/languages/cmake";
import cpp from "highlight.js/lib/languages/cpp";
import ini from "highlight.js/lib/languages/ini";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import powershell from "highlight.js/lib/languages/powershell";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import typescript from "highlight.js/lib/languages/typescript";
import yaml from "highlight.js/lib/languages/yaml";
import type { SyntaxRequest, SyntaxResult, WorkspaceCodeLanguage } from "./workspaceCodeLanguage";

const grammars: Record<WorkspaceCodeLanguage, typeof python> = {
  bash, c, cmake, cpp, ini, javascript, json, powershell, python, rust, typescript, yaml,
};
for (const [name, grammar] of Object.entries(grammars)) hljs.registerLanguage(name, grammar);

self.onmessage = ({ data: { language, text } }: MessageEvent<SyntaxRequest>) => {
  const { value } = hljs.highlight(text, { language, ignoreIllegals: true });
  // The textarea gives a trailing newline its own line even when it is empty.
  const result: SyntaxResult = { language, text, html: text.endsWith("\n") ? `${value}\n` : value };
  self.postMessage(result);
};
