import { useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { errorMessage, type Project } from "../../api";
import { useProjects } from "../../state/projects";
import { basename, cleanPath } from "../paths";
import { Button } from "../ui/Button";
import { Field } from "../ui/Field";

export interface AddProjectFormProps {
  onDone: (project: Project | null) => void;
}

/**
 * Registers a folder by absolute path. A browser cannot hand out absolute paths from a folder
 * picker, so the form is built around pasting: quotes from "경로로 복사" are stripped and the
 * server's validation message is shown inline.
 */
export function AddProjectForm({ onDone }: AddProjectFormProps) {
  const { createProject } = useProjects();
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const pathRef = useRef<HTMLInputElement>(null);

  const cleaned = cleanPath(path);

  async function submit(event: FormEvent) {
    event.preventDefault();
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
    if (event.key === "Escape" && !busy) {
      event.stopPropagation();
      onDone(null);
    }
  }

  return (
    <form className="ss-add-project" onSubmit={(event) => void submit(event)} onKeyDown={handleKeyDown}>
      <Field
        label="폴더 경로"
        error={error}
        hint="탐색기 주소 표시줄이나 '경로로 복사'로 복사한 경로를 붙여넣으세요. 따옴표는 자동으로 제거됩니다."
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
        <Button size="sm" variant="ghost" onClick={() => onDone(null)} disabled={busy}>
          취소
        </Button>
        <Button size="sm" variant="primary" type="submit" busy={busy}>
          등록
        </Button>
      </div>
    </form>
  );
}
