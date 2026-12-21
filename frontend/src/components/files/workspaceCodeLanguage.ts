import { basename } from "../paths";

export type WorkspaceCodeLanguage = "bash" | "c" | "cmake" | "cpp" | "ini" | "javascript" | "json"
  | "powershell" | "python" | "rust" | "typescript" | "yaml";

const languagesByExtension = new Map<string, WorkspaceCodeLanguage>([
  [".bash", "bash"], [".sh", "bash"],
  [".c", "c"],
  [".c++", "cpp"], [".cc", "cpp"], [".cp", "cpp"], [".cpp", "cpp"], [".cxx", "cpp"],
  [".h", "cpp"], [".h++", "cpp"], [".hh", "cpp"], [".hpp", "cpp"], [".hxx", "cpp"],
  [".inl", "cpp"], [".ipp", "cpp"], [".tpp", "cpp"], [".cppm", "cpp"], [".ixx", "cpp"],
  [".cmake", "cmake"],
  [".ini", "ini"], [".toml", "ini"],
  [".cjs", "javascript"], [".js", "javascript"], [".jsx", "javascript"], [".mjs", "javascript"],
  [".json", "json"], [".jsonc", "json"],
  [".ps1", "powershell"], [".psd1", "powershell"], [".psm1", "powershell"],
  [".py", "python"], [".pyi", "python"], [".pyw", "python"],
  [".rs", "rust"],
  [".cts", "typescript"], [".mts", "typescript"], [".ts", "typescript"], [".tsx", "typescript"],
  [".yaml", "yaml"], [".yml", "yaml"],
]);

export function workspaceCodeLanguage(path: string): WorkspaceCodeLanguage | undefined {
  const name = basename(path);
  const extension = name.slice(Math.max(name.lastIndexOf("."), 0));
  if (extension === ".C") return "cpp";
  const lowerName = name.toLowerCase();
  if (lowerName === "cmakelists.txt" || lowerName.endsWith(".cmake.in")) return "cmake";
  return languagesByExtension.get(extension.toLowerCase());
}

export interface SyntaxRequest {
  language: WorkspaceCodeLanguage;
  text: string;
}

export interface SyntaxResult extends SyntaxRequest {
  html: string;
}
