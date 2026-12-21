import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { workspaceCodeLanguage, type SyntaxRequest, type SyntaxResult } from "./workspaceCodeLanguage";
import "./WorkspaceCodeInput.css";

interface WorkspaceCodeInputProps {
  path: string;
  value: string;
  onChange: (value: string) => void;
  readOnly: boolean;
  visible: boolean;
  hidden?: boolean;
}

export function WorkspaceCodeInput({ path, value, onChange, readOnly, visible, hidden }: WorkspaceCodeInputProps) {
  const language = workspaceCodeLanguage(path);
  const enabled = visible && !hidden && language !== undefined;
  const worker = useRef<Worker | null>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const overlay = useRef<HTMLDivElement>(null);
  const [result, setResult] = useState<SyntaxResult | null>(null);
  const [composing, setComposing] = useState(false);
  const html = enabled && !composing && language === result?.language && value === result.text
    ? result.html : undefined;

  useEffect(() => {
    if (!enabled || typeof Worker === "undefined") return;
    let highlighter: Worker;
    try {
      highlighter = new Worker(new URL("./workspaceSyntax.worker.ts", import.meta.url), { type: "module" });
    } catch {
      return;
    }
    worker.current = highlighter;
    highlighter.onmessage = ({ data }: MessageEvent<SyntaxResult>) => setResult(data);
    return () => {
      highlighter.terminate();
      worker.current = null;
    };
  }, [enabled]);

  useEffect(() => {
    if (!enabled || !worker.current || composing) return;
    const highlighter = worker.current;
    const request: SyntaxRequest = { language, text: value };
    if (value.length < 32_768) {
      highlighter.postMessage(request);
      return;
    }
    const timer = window.setTimeout(() => highlighter.postMessage(request), 100);
    return () => window.clearTimeout(timer);
  }, [composing, enabled, language, value]);

  useLayoutEffect(() => {
    const textarea = input.current;
    const layer = overlay.current;
    if (!textarea || !layer) return;
    const fitLayer = () => {
      layer.style.width = `${textarea.clientWidth}px`;
      layer.style.height = `${textarea.clientHeight}px`;
      layer.scrollTop = textarea.scrollTop;
      layer.scrollLeft = textarea.scrollLeft;
    };
    fitLayer();
    if (typeof ResizeObserver === "undefined") return;
    const resize = new ResizeObserver(fitLayer);
    resize.observe(textarea);
    return () => resize.disconnect();
  }, [html]);

  const textarea = (
    <textarea ref={input} aria-label="파일 내용" className="ss-file-editor__input" value={value}
      onChange={(event) => onChange(event.target.value)} spellCheck={false} autoCapitalize="off" autoComplete="off"
      wrap="off" readOnly={readOnly} aria-busy={readOnly || undefined} hidden={hidden}
      data-highlighted={html !== undefined || undefined}
      onCompositionStart={() => setComposing(true)} onCompositionEnd={() => setComposing(false)}
      onScroll={({ currentTarget }) => {
        const layer = overlay.current;
        if (!layer) return;
        layer.scrollTop = currentTarget.scrollTop;
        layer.scrollLeft = currentTarget.scrollLeft;
      }} />
  );

  if (language === undefined) return textarea;
  return (
    <div className="ss-file-editor__code" hidden={hidden}>
      {textarea}
      {html !== undefined && (
        <div ref={overlay} className="ss-file-editor__highlight" aria-hidden inert>
          {/* highlight.js escapes source text and generates only grammar spans. */}
          <code dangerouslySetInnerHTML={{ __html: html }} />
        </div>
      )}
    </div>
  );
}
