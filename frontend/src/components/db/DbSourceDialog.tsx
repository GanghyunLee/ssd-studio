import { useRef, useState, type FormEvent } from "react";
import type { DbEngine, DbSource, DbSourceSettings } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { useResource } from "../../state/useResource";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";
import { DbScopeDialog } from "./DbScopeDialog";

export const dbEngineName = { mysql: "MySQL", oracle: "Oracle" } satisfies Record<DbEngine, string>;

const dbDefaultPort = { mysql: 3306, oracle: 1521 } satisfies Record<DbEngine, number>;

interface DbSourceDialogProps {
  onClose: () => void;
  onCreated: (source: DbSource) => void;
  editing?: { source: DbSource; settings: DbSourceSettings };
}

export function DbSourceEditor({ source, onClose, onSaved, scopeOnly }: {
  source: DbSource;
  scopeOnly?: boolean;
  onClose: () => void;
  onSaved: (source: DbSource) => void;
}) {
  const { api } = useStudioDeps();
  const { data, error, reload } = useResource(source.id, (signal) => api.getDbSourceSettings(source.id, signal));
  if (!data) {
    return <Dialog title={scopeOnly ? "스키마·테이블 선택" : "데이터 소스 편집"} onClose={onClose}>
      {error ? <InlineError error={error} onRetry={reload} /> : <p role="status">접속 정보 불러오는 중…</p>}
    </Dialog>;
  }
  if (scopeOnly) return <DbScopeDialog source={source} settings={data} onClose={onClose} onSaved={onSaved} />;
  return <DbSourceDialog editing={{ source, settings: data }} onClose={onClose} onCreated={onSaved} />;
}

export function DbSourceDialog({ onClose, onCreated, editing }: DbSourceDialogProps) {
  const initial = editing?.settings;
  const { api } = useStudioDeps();
  const form = useRef<HTMLFormElement>(null);
  const [engine, setEngine] = useState<DbEngine>(initial?.engine ?? "mysql");
  const [port, setPort] = useState(String(initial?.port ?? dbDefaultPort[engine]));
  const [sid, setSid] = useState(initial?.oracle_sid ?? false);
  const [tls, setTls] = useState(initial?.tls ?? true);
  const [clearPassword, setClearPassword] = useState(false);
  const [pending, setPending] = useState<"test" | "submit" | null>(null);
  const request = useRef(false);
  const [tested, setTested] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(action: "test" | "submit") {
    if (request.current || !form.current?.reportValidity()) return;
    const data = new FormData(form.current);
    const field = (name: string) => String(data.get(name) ?? "");
    const input: DbSourceSettings = {
      name: field("name").trim(), engine, host: field("host").trim(), port: Number(port),
      database: field("database").trim(), username: field("username").trim(), tls,
      ...(engine === "oracle" && sid && { oracle_sid: true }),
      ...(engine === "oracle" && initial?.oracle_scope && { oracle_scope: initial.oracle_scope }),
    };
    if (!input.name || !input.host || !input.database || !input.username) {
      setError(new Error("이름, 호스트, 데이터베이스 및 사용자 이름을 입력하세요."));
      return;
    }
    request.current = true;
    setPending(action);
    setError(null);
    setTested(false);
    try {
      const password = field("password");
      const edit = { ...input, password: clearPassword ? "" : password || undefined };
      if (action === "test") {
        if (editing) await api.testDbSourceEdit(editing.source.id, edit);
        else await api.testDbSource({ ...input, password });
        setTested(true);
      } else {
        onCreated(editing
          ? await api.updateDbSource(editing.source.id, edit)
          : await api.createDbSource({ ...input, password }));
      }
    } catch (failure) {
      setError(failure);
    } finally {
      request.current = false;
      setPending(null);
    }
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    void submit("submit");
  }

  return (
    <Dialog title={editing ? "데이터 소스 편집" : "데이터 소스 등록"}
      size="md" onClose={() => { if (!request.current) onClose(); }}
      description="조회 전용 계정을 사용하세요. Windows에서는 비밀번호를 자격 증명 관리자에 저장합니다."
      footer={<>
        <Button variant="ghost" disabled={pending !== null} onClick={onClose}>취소</Button>
        <Button busy={pending === "test"} disabled={pending !== null}
          onClick={() => void submit("test")}>연결 테스트</Button>
        <Button variant="primary" busy={pending === "submit"} disabled={pending !== null}
          onClick={() => form.current?.requestSubmit()}>{editing ? "저장" : "등록"}</Button>
      </>}>
      <form ref={form} onSubmit={onSubmit} onChange={() => { setTested(false); setError(null); }} autoComplete="off">
        <fieldset className="ss-db-source-form" disabled={pending !== null}>
          <label>이름<input className="ss-input" name="name" defaultValue={initial?.name}
            placeholder="예를 들어 매출 조회" maxLength={128} required /></label>
          <label>엔진<select className="ss-select" name="engine" value={engine} onChange={(event) => {
            const next = event.target.value as DbEngine;
            if (!port || Number(port) === dbDefaultPort[engine]) setPort(String(dbDefaultPort[next]));
            setEngine(next);
          }}>
            <option value="mysql">MySQL</option>
            <option value="oracle">Oracle</option>
          </select></label>
          <label>호스트<input className="ss-input" name="host" defaultValue={initial?.host} maxLength={253} required /></label>
          <label>포트<input className="ss-input" name="port" type="number" min={1} max={65535} step={1}
            value={port} onChange={(event) => setPort(event.target.value)} required /></label>
          {engine === "oracle" && <label>접속 방식
            <select className="ss-select" value={sid ? "sid" : "service"} onChange={(event) => setSid(event.target.value === "sid")}>
              <option value="service">서비스 이름</option>
              <option value="sid">SID</option>
            </select>
          </label>}
          <label className={engine === "mysql" ? "ss-db-source-form__full" : undefined}>
            {engine === "oracle" ? (sid ? "SID" : "서비스 이름") : "데이터베이스"}
            <input className="ss-input" name="database" defaultValue={initial?.database} maxLength={255} required />
          </label>
          <label>사용자 이름<input className="ss-input" name="username" defaultValue={initial?.username} maxLength={255} required /></label>
          <label>비밀번호<input className="ss-input" name="password" type="password"
            maxLength={4096} autoComplete="new-password" disabled={clearPassword}
            placeholder={editing && editing.source.credential_status !== "missing" ? "비워 두면 기존 비밀번호 유지" : undefined} /></label>
          <label className="ss-db-source-form__tls"><input name="tls" type="checkbox"
            checked={tls} onChange={(event) => setTls(event.target.checked)} /> TLS 사용</label>
          {editing && <label className="ss-db-source-form__tls"><input type="checkbox"
            checked={clearPassword} onChange={(event) => setClearPassword(event.target.checked)} /> 비밀번호 없이 연결</label>}
          {editing && <p className="ss-db-source-form__full ss-db__warning">
            이름 외 접속 정보를 바꾸면 비밀번호를 다시 입력하세요. 변경 사항을 저장하면 기존 SQL 초안과 조회 결과가 사라집니다.
          </p>}
          {engine === "oracle" && <p className="ss-db-source-form__full ss-db__hint">
            Oracle Thin · {tls ? "TCPS" : "TCP"} · {sid ? "SID" : "서비스 이름"} · 포트 {port}
            <br />JDBC 주소에서 포트 뒤가 <code>/이름</code>이면 서비스 이름, <code>:이름</code>이면 SID를 선택하세요.
            <br />{tls
              ? "TLS를 켜면 TCPS로 연결합니다. JDBC 주소에 프로토콜이 없으면 기본은 TCP입니다. 기존 SSL 설정과 포트를 확인하세요."
              : "TLS를 사용하지 않습니다. 서버가 TCP 연결을 허용하는지 확인하세요."}
          </p>}
        </fieldset>
        {pending === "test" && <p className="ss-db__hint" role="status">연결 테스트 중… 최대 15초간 기다립니다.</p>}
        {tested && <p className="ss-db__success" role="status">연결 테스트에 성공했습니다.</p>}
        {error !== null && <InlineError error={error} />}
      </form>
    </Dialog>
  );
}
