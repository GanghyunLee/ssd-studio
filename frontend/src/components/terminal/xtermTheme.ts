import type { ITheme } from "@xterm/xterm";
import type { ResolvedTheme } from "../../state/preferences";

/**
 * Monospace stack with Hangul coverage: Latin from a coding font, Korean from D2Coding (if
 * installed) or the OS Korean UI font. xterm.js renders Hangul as double-width cells.
 */
export const TERMINAL_FONT_FAMILY =
  '"JetBrains Mono", "Cascadia Mono", "D2Coding", Consolas, "SF Mono", Menlo, "Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans Mono CJK KR", monospace';

// xterm needs concrete colours; these mirror `--ss-terminal-bg` and the text tokens in tokens.css.
const DARK: ITheme = {
  background: "#0b0d0f",
  foreground: "#d9dee3",
  cursor: "#62d6b8",
  cursorAccent: "#0b0d0f",
  selectionBackground: "rgba(98, 214, 184, 0.28)",
  selectionInactiveBackground: "rgba(154, 163, 173, 0.2)",
  scrollbarSliderBackground: "rgba(154, 163, 173, 0.18)",
  scrollbarSliderHoverBackground: "rgba(154, 163, 173, 0.3)",
  scrollbarSliderActiveBackground: "rgba(154, 163, 173, 0.4)",
  black: "#1b1f23",
  red: "#f0736c",
  green: "#7cc98f",
  yellow: "#e3b052",
  blue: "#70a9ff",
  magenta: "#c792f4",
  cyan: "#56c8d8",
  white: "#c7ced5",
  brightBlack: "#5d6670",
  brightRed: "#ff8f88",
  brightGreen: "#9be0ab",
  brightYellow: "#f2c875",
  brightBlue: "#94bfff",
  brightMagenta: "#dab0fa",
  brightCyan: "#7fdbe7",
  brightWhite: "#f2f4f6",
};

const LIGHT: ITheme = {
  background: "#fbfbfc",
  foreground: "#1f2429",
  cursor: "#0f8a6e",
  cursorAccent: "#fbfbfc",
  selectionBackground: "rgba(15, 138, 110, 0.2)",
  selectionInactiveBackground: "rgba(89, 99, 110, 0.14)",
  scrollbarSliderBackground: "rgba(89, 99, 110, 0.18)",
  scrollbarSliderHoverBackground: "rgba(89, 99, 110, 0.28)",
  scrollbarSliderActiveBackground: "rgba(89, 99, 110, 0.38)",
  black: "#1f2429",
  red: "#c6362f",
  green: "#23864a",
  yellow: "#946200",
  blue: "#2160c4",
  magenta: "#8a3fbf",
  cyan: "#0f7f91",
  white: "#8a939c",
  brightBlack: "#5f6973",
  brightRed: "#e04b43",
  brightGreen: "#2f9e5a",
  brightYellow: "#b07a10",
  brightBlue: "#3a78db",
  brightMagenta: "#a056d6",
  brightCyan: "#1b97ab",
  brightWhite: "#3a4148",
};

export function xtermTheme(theme: ResolvedTheme): ITheme {
  return theme === "light" ? LIGHT : DARK;
}
