import { useState } from "react";
import type { GitAction, GitStatus } from "../../api/git";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";

export const labels: Record<GitAction, string> = {
  "stage-modules": "모든 포인터 스테이징",
  "set-remote": "원격 URL 변경", "remove-remote": "원격 제거",
  "stage-hunk": "구간 스테이징", "unstage-hunk": "구간 해제", rebase: "리베이스",
  init: "저장소 초기화", clone: "복제", stage: "스테이징", unstage: "스테이징 해제",
  "stage-all": "모두 스테이징", "unstage-all": "모두 해제", discard: "변경 버리기",
  ours: "현재 버전 사용", theirs: "상대 버전 사용", commit: "커밋", amend: "마지막 커밋 수정",
  switch: "브랜치 전환", branch: "브랜치 만들기", track: "추적 브랜치 만들기",
  "delete-branch": "브랜치 삭제", merge: "현재 브랜치에 병합", abort: "작업 중단",
  continue: "계속 진행", "cherry-pick": "체리픽", revert: "되돌리기 커밋 생성", reset: "리셋",
  tag: "태그 추가", "delete-tag": "태그 삭제", stash: "변경 보관", apply: "보관 내용 적용",
  pop: "적용 후 보관 해제", drop: "보관 내용 삭제", fetch: "Fetch", pull: "Pull", push: "Push",
  "add-remote": "원격 추가", "add-module": "서브모듈 추가", sync: "URL 동기화",
  update: "초기화 및 갱신", "update-remote": "원격 최신으로 갱신",
};

const notes: Partial<Record<GitAction, string>> = {
  "set-remote": "기본 URL을 교체합니다. 별도 설정한 Push URL은 유지됩니다.",
  "remove-remote": "이 저장소에서 원격 설정과 해당 원격 추적 브랜치를 삭제합니다. 서버 저장소는 유지됩니다.",
  "stage-modules": "아래 모듈의 현재 HEAD를 상위 인덱스에 기록합니다. 모듈 내부의 미커밋 변경은 포함되지 않습니다.",
  init: "이 폴더에 Git 저장소를 만듭니다. 파일은 자동으로 추가하지 않습니다.",
  clone: "선택한 빈 폴더로 원격 저장소를 복제합니다.",
  discard: "이 파일의 작업 내용을 인덱스 버전으로 덮어씁니다. 되돌릴 수 없습니다.",
  ours: "작업 파일을 현재 쪽 버전으로 덮어씁니다. 결과를 확인한 뒤 스테이징하세요.",
  theirs: "작업 파일을 상대 쪽 버전으로 덮어씁니다. 결과를 확인한 뒤 스테이징하세요.",
  amend: "스테이징된 내용과 입력한 메시지로 마지막 커밋을 교체합니다. 커밋 ID가 바뀝니다.",
  switch: "작업 폴더를 전환합니다. 충돌하지 않는 로컬 변경은 유지됩니다.",
  branch: "새 로컬 브랜치를 만들고 바로 전환합니다.",
  track: "원격 브랜치를 추적하는 새 로컬 브랜치로 전환합니다.",
  "delete-branch": "병합된 로컬 브랜치를 삭제합니다. 원격에는 영향을 주지 않습니다.",
  "delete-tag": "로컬 태그를 삭제합니다.",
  merge: "선택한 참조를 현재 브랜치에 병합합니다. 충돌 시 변경 패널에서 해결하세요.",
  rebase: "현재 브랜치의 커밋을 선택한 참조 위에 다시 적용합니다. 커밋 ID가 바뀌므로 공유한 커밋에 주의하세요.",
  abort: "현재 작업을 취소합니다. 충돌 해결 중 편집한 내용이 사라질 수 있습니다.",
  continue: "스테이징된 충돌 해결 내용을 포함해 작업을 계속합니다.",
  revert: "이 커밋의 변경을 반대로 적용한 새 커밋을 만듭니다.",
  reset: "현재 브랜치 또는 분리된 HEAD를 선택한 커밋으로 이동합니다.",
  "cherry-pick": "선택한 커밋의 변경을 현재 HEAD에 적용하고 커밋합니다.",
  stash: "미추적 파일을 포함해 변경을 보관하고 작업 폴더를 정리합니다. 서브모듈 내부 변경은 따로 보관하세요.",
  apply: "현재 작업 폴더에 보관한 변경을 적용합니다.",
  pop: "작업 폴더에 변경을 적용하고 성공하면 보관 목록에서 삭제합니다.",
  drop: "이 stash를 삭제합니다. 보관된 변경이 사라집니다.",
  pull: "선택한 원격 브랜치에서 현재 브랜치로 fast-forward가 가능할 때만 가져옵니다.",
  push: "현재 브랜치의 커밋을 아래 원격 브랜치에 게시하고 추적 대상으로 설정합니다.",
  sync: ".gitmodules의 URL로 로컬 설정을 재귀적으로 교체합니다.",
  update: "중첩 모듈까지 초기화하고 인덱스에 기록된 커밋으로 체크아웃합니다. 현재 브랜치에서 분리될 수 있습니다.",
  "update-remote": "중첩 모듈까지 원격 추적 브랜치의 최신 커밋으로 체크아웃합니다. HEAD가 분리될 수 있습니다. 확인 후 상위에서 포인터를 스테이징하세요.",
  "add-module": "지정한 경로에 복제하고 .gitmodules와 서브모듈 포인터를 스테이징합니다.",
};

const resetModes = [
  { value: "soft", label: "Soft · HEAD만 이동", description: "스테이징한 내용과 작업 파일을 유지합니다." },
  { value: "mixed", label: "Mixed · 인덱스도 리셋", description: "작업 파일은 유지합니다. 작업 파일과 다르게 스테이징한 내용은 사라질 수 있습니다." },
  { value: "hard", label: "Hard · 작업 파일까지 리셋", description: "추적 파일을 대상 커밋으로 덮어씁니다. 커밋하지 않은 변경은 사라집니다." },
] as const;

export type Run = (action: GitAction, target?: string, value?: string) => void;
export interface Request { action: GitAction; target: string; value: string }

export function GitDialog({ request, state, root, onClose, run }: {
  request: Request; state: GitStatus | null; root: string; onClose: () => void; run: Run;
}) {
  const { action } = request;
  const network = ["pull", "push", "fetch"].includes(action);
  const remote = state?.upstream_remote;
  const defaultRemote = remote ? (state?.remotes.includes(remote) ? remote : "") : state?.remotes[0] || "";
  const [target, setTarget] = useState(network ? defaultRemote : request.target);
  const [value, setValue] = useState(network ? state?.upstream_branch || state?.branch || ""
    : action === "track" ? request.target.split("/").slice(3).join("/")
    : action === "reset" ? "mixed" : request.value);
  const resetMode = action === "reset" ? resetModes.find((mode) => mode.value === value) : undefined;
  const deletesFile = (action === "ours" || action === "theirs") &&
    state?.files.some((file) => file.path === target && (file.deleted_side === action || file.deleted_side === "both"));
  const targetLabel = ({ branch: "브랜치 이름", tag: "태그 이름", clone: "저장소 URL",
    "add-module": "새 폴더 경로", "add-remote": "원격 이름" } as Partial<Record<GitAction, string>>)[action];
  const valueLabel = ({ "add-module": "저장소 URL", "add-remote": "저장소 URL", "set-remote": "새 저장소 URL", track: "로컬 브랜치 이름",
    pull: "원격 브랜치", push: "원격 브랜치", stash: "메모 (선택)" } as Partial<Record<GitAction, string>>)[action];
  const danger = resetMode?.value === "hard" || ["discard", "drop", "delete-branch", "delete-tag", "abort", "ours", "theirs", "remove-remote"].includes(action);
  const disabled = ((network || targetLabel) && !target.trim()) || (valueLabel && action !== "stash" && !value.trim());
  const description = deletesFile ? "선택한 쪽에서 삭제된 파일입니다. 작업 파일을 삭제하고 삭제를 스테이징합니다." : notes[action];
  return <Dialog title={labels[action]} description={description} onClose={onClose} size="sm"
    footer={<><Button onClick={onClose}>취소</Button>
      <Button type="submit" form="git-action" variant={danger ? "danger" : "primary"} disabled={!!disabled}>{labels[action]}</Button></>}>
    <form className="gs-form" id="git-action" onSubmit={(e) => {
      e.preventDefault();
      if (!disabled) run(action, targetLabel ? target.trim() : target, valueLabel ? value.trim() : value);
    }}>
      <code>{root} {state && <strong> · {state.branch || state.head.slice(0, 8)}</strong>}</code>
      {action === "stage-modules" && state?.modules.filter((m) => m.head && m.head !== m.index).map((m) =>
        <code key={m.path}>{m.path} · {m.index.slice(0, 8)} → {m.head.slice(0, 8)}</code>)}
      {network ? <label>원격<select value={target} onChange={(e) => setTarget(e.target.value)}>
        {!defaultRemote && <option value="">원격 선택</option>}
        {state?.remotes.map((name) => <option key={name}>{name}</option>)}</select></label>
        : targetLabel ? <label>{targetLabel}<input required value={target} onChange={(e) => setTarget(e.target.value)} /></label>
        : action === "reset" ? <code>{state?.branch || "HEAD"} {state?.head.slice(0, 10)} → {target}</code>
        : target ? <code>{target}</code> : ["update", "update-remote", "sync"].includes(action) && <strong>전체 서브모듈</strong>}
      {(network || action === "set-remote" || action === "remove-remote") && <code>{state?.remote_urls[target]?.join("\n")}</code>}
      {resetMode ? <>
        <label>리셋 방식<select value={value} onChange={(e) => setValue(e.target.value)} aria-describedby="git-reset-effect">
          {resetModes.map((mode) => <option key={mode.value} value={mode.value}>{mode.label}</option>)}
        </select></label>
        <span id="git-reset-effect" className={danger ? "gs-warn" : undefined}>{resetMode.description}</span>
      </> : valueLabel ? <label>{valueLabel}<input value={value} onChange={(e) => setValue(e.target.value)}
        placeholder={valueLabel.includes("URL") ? "HTTPS / SSH" : undefined} /></label> : value && <code>
          {["pop", "apply", "drop"].includes(action) ? "stash@{" + value + "}" : value}
        </code>}
    </form>
  </Dialog>;
}
