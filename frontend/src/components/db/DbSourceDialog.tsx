import { useRef, useState, type FormEvent } from "react";
import type { DbEngine, DbSource, DbSourceInput } from "../../api/studio";
import { useStudioDeps } from "../../state/StudioContext";
import { Button } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { InlineError } from "../ui/Feedback";

export const dbEngineName = { mysql: "MySQL", oracle: "Oracle" } satisfies Record<DbEngine, string>;

const dbDefaultPort = { mysql: 3306, oracle: 1521 } satisfies Record<DbEngine, number>;

export function DbSourceDialog({ onClose, onCreated }: {
  onClose: () => void;
  onCreated: (source: DbSource) => void;
}) {
  const { api } = useStudioDeps();
  const form = useRef<HTMLFormElement>(null);
  const [engine, setEngine] = useState<DbEngine>("mysql");
  const [port, setPort] = useState(String(dbDefaultPort.mysql));
  const [pending, setPending] = useState<"test" | "register" | null>(null);
  const request = useRef(false);
  const [tested, setTested] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function submit(action: "test" | "register") {
    if (request.current || !form.current?.reportValidity()) return;
    const data = new FormData(form.current);
    const field = (name: string) => String(data.get(name) ?? "");
    const input: DbSourceInput = {
      name: field("name").trim(), engine, host: field("host").trim(), port: Number(port),
      database: field("database").trim(), username: field("username").trim(),
      password: field("password"), tls: data.has("tls"),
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
      if (action === "test") {
        await api.testDbSource(input);
        setTested(true);
      } else {
        onCreated(await api.createDbSource(input));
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
    void submit("register");
  }

  return (
    <Dialog title="데이터 소스 등록" size="md" onClose={() => { if (!request.current) onClose(); }}
      description="조회 전용 계정을 사용하세요. 소스와 비밀번호는 앱이 실행되는 동안 서버 메모리에만 보관됩니다."
      footer={<>
        <Button variant="ghost" disabled={pending !== null} onClick={onClose}>취소</Button>
        <Button busy={pending === "test"} disabled={pending !== null} onClick={() => void submit("test")}>연결 테스트</Button>
        <Button variant="primary" busy={pending === "register"} disabled={pending !== null}
          onClick={() => form.current?.requestSubmit()}>등록</Button>
      </>}>
      <form ref={form} onSubmit={onSubmit} onChange={() => { setTested(false); setError(null); }} autoComplete="off">
        <fieldset className="ss-db-source-form" disabled={pending !== null}>
          <label>이름<input className="ss-input" name="name" placeholder="예를 들어 매출 조회" maxLength={128} required /></label>
          <label>엔진<select className="ss-select" name="engine" value={engine} onChange={(event) => {
            const next = event.target.value as DbEngine;
            if (!port || Number(port) === dbDefaultPort[engine]) setPort(String(dbDefaultPort[next]));
            setEngine(next);
          }}>
            <option value="mysql">MySQL</option>
            <option value="oracle">Oracle</option>
          </select></label>
          <label>호스트<input className="ss-input" name="host" maxLength={253} required /></label>
          <label>포트<input className="ss-input" name="port" type="number" min={1} max={65535} step={1}
            value={port} onChange={(event) => setPort(event.target.value)} required /></label>
          <label className="ss-db-source-form__full">{engine === "oracle" ? "서비스 이름" : "데이터베이스"}
            <input className="ss-input" name="database" maxLength={255} required />
          </label>
          <label>사용자 이름<input className="ss-input" name="username" maxLength={255} required /></label>
          <label>비밀번호<input className="ss-input" name="password" type="password" maxLength={4096} autoComplete="new-password" /></label>
          <label className="ss-db-source-form__tls"><input name="tls" type="checkbox" defaultChecked /> TLS 사용</label>
        </fieldset>
        {tested && <p className="ss-db__success" role="status">연결 테스트에 성공했습니다.</p>}
        {error !== null && <InlineError error={error} />}
      </form>
    </Dialog>
  );
}
