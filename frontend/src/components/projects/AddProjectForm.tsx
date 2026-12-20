import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { errorMessage, isAbortError, type Project } from "../../api";
import { useBootstrap } from "../../state/catalog";
import { useProjects } from "../../state/projects";
import { useApi } from "../../state/StudioContext";
import { basename, cleanPath } from "../paths";
import { Button } from "../ui/Button";
import { Field } from "../ui/Field";

export interface AddProjectFormProps {
  onDone: (project: Project | null) => void;
}

/**
 * Registers a folder by absolute path. A browser cannot hand out absolute paths from a folder
 * picker, so the form is built around pasting: quotes from "경로로 복사" are stripped and the
 * server's validation message is shown inline. On a Windows server "찾아보기…" asks the server to
 * open the native folder picker (it runs on the user's own desktop, architecture.md §4.2) and
 * fills the path field with the choice; the user still presses 등록. While that window is open the
 * form cannot be submitted, and 취소/Escape cancel the picker instead of closing the form: the
 * request is aborted and the server closes the window it opened. Unmounting (sidebar "+") aborts too.
 */
export function AddProjectForm({ onDone }: AddProjectFormProps) {
  const api = useApi();
  const { host } = useBootstrap();
  const { createProject } = useProjects();
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const pathRef = useRef<HTMLInputElement>(null);
  const browseRef = useRef<AbortController | null>(null);

  useEffect(() => () => browseRef.current?.abort(), []);

  const cleaned = cleanPath(path);
  const canBrowse = host.os.toLowerCase() === "windows";

  /** The request stays open while the user browses; cancelling leaves the field as it was. */
  async function browse() {
    const controller = new AbortController();
    browseRef.current = controller;
    setBrowsing(true);
    setError(null);
    try {
      const result = await api.pickFolder(cleaned ? { initial: cleaned } : {}, controller.signal);
      if (result.path !== null) setPath(result.path);
    } catch (caught) {
      if (!controller.signal.aborted && !isAbortError(caught)) setError(errorMessage(caught));
    } finally {
      if (browseRef.current === controller) browseRef.current = null;
      setBrowsing(false);
      pathRef.current?.focus();
    }
  }

  /** 취소/Escape while the picker is open: drop the request; the server closes the window. */
  function cancelBrowse() {
    browseRef.current?.abort();
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (browsing) return;
    if (!cleaned) {
      setError("폴더의 절대 경로를 입력하세요.");
      pathRef.current?.focus();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const project = await createProject({ path: cleaned, ...(name.trim() ? { name: name.trim() } : {}) });
      onDone(project);
    } catch (caught) {
      setError(errorMessage(caught));
      setBusy(false);
      pathRef.current?.focus();
    }
  }

  function handleKeyDown(event: KeyboardEvent) {
    if (event.key !== "Escape" || busy) return;
    event.stopPropagation();
    if (browsing) cancelBrowse();
    else onDone(null);
  }

  return (
    <form className="ss-add-project" onSubmit={(event) => void submit(event)} onKeyDown={handleKeyDown}>
      <Field
        label="폴더 경로"
        error={error}
        hint={
          browsing
            ? "열린 폴더 선택 창에서 폴더를 고르세요. 아래 '취소'나 Esc를 누르면 그 창이 닫힙니다."
            : canBrowse
              ? "경로를 붙여넣거나 '찾아보기…'로 폴더를 고르세요. 따옴표는 자동으로 제거됩니다."
              : "탐색기 주소 표시줄이나 '경로로 복사'로 복사한 경로를 붙여넣으세요. 따옴표는 자동으로 제거됩니다."
        }
        action={
          canBrowse ? (
            <Button busy={browsing} disabled={busy} onClick={() => void browse()} title="Windows 폴더 선택 창을 엽니다">
              찾아보기…
            </Button>
          ) : undefined
        }
      >
        <input
          ref={pathRef}
          className="ss-input ss-input--mono"
          value={path}
          onChange={(event) => {
            setPath(event.target.value);
            if (error) setError(null);
          }}
          placeholder="D:\work\firmware"
          readOnly={browsing}
          spellCheck={false}
          autoComplete="off"
          autoFocus
        />
      </Field>
      <Field label="표시 이름" optional>
        <input
          className="ss-input"
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder={cleaned ? basename(cleaned) : "폴더 이름을 사용"}
          autoComplete="off"
        />
      </Field>
      <div className="ss-add-project__actions">
        <Button
          size="sm"
          variant="ghost"
          onClick={() => (browsing ? cancelBrowse() : onDone(null))}
          disabled={busy}
          title={browsing ? "열린 폴더 선택 창을 닫습니다" : undefined}
        >
          취소
        </Button>
        <Button size="sm" variant="primary" type="submit" busy={busy} disabled={browsing}>
          등록
        </Button>
      </div>
    </form>
  );
}
