import { Bot, Cpu } from "lucide-react";
import claudeIcon from "./brands/claude.svg";
import codexIcon from "./brands/codex.png";

export function ProviderIcon({ kind, size = 16, className }: { kind?: string; size?: number; className?: string }) {
  const src = kind === "claude" ? claudeIcon : kind === "codex" ? codexIcon : null;
  const Icon = kind === "local" ? Cpu : Bot;
  return src
    ? <img src={src} width={size} height={size} className={className} alt="" aria-hidden="true" />
    : <Icon size={size} className={className} aria-hidden="true" />;
}
