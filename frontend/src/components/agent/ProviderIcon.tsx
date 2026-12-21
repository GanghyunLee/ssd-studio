import { Bot } from "lucide-react";
import claudeIcon from "./brands/claude.svg";
import codexIcon from "./brands/codex.png";

export function ProviderIcon({ kind, size = 16, className }: { kind?: string; size?: number; className?: string }) {
  const src = kind === "claude" ? claudeIcon : kind === "codex" ? codexIcon : null;
  return src
    ? <img src={src} width={size} height={size} className={className} alt="" aria-hidden="true" />
    : <Bot size={size} className={className} aria-hidden="true" />;
}
