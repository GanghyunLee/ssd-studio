import type { ReactNode } from "react";
import { BrandMark } from "./BrandMark";

/** Whole-window message (session expired, backend unreachable, starting up). */
export function FullPageState({
  title,
  children,
  actions,
  role = "status",
}: {
  title: ReactNode;
  children?: ReactNode;
  actions?: ReactNode;
  role?: "status" | "alert";
}) {
  return (
    <main className="ss-fullpage">
      <div className="ss-fullpage__card" role={role}>
        <div className="ss-fullpage__brand">
          <BrandMark size={22} />
          <span>SSD Studio</span>
        </div>
        <h1 className="ss-fullpage__title">{title}</h1>
        {children && <div className="ss-fullpage__body">{children}</div>}
        {actions && <div className="ss-fullpage__actions">{actions}</div>}
      </div>
    </main>
  );
}

export function SessionExpired() {
  return (
    <FullPageState title="세션이 만료되었습니다 — 터미널에 출력된 주소로 다시 접속하세요" role="alert">
      <p>
        <code>ssd-studio</code>를 실행한 터미널에 표시된{" "}
        <code>http://127.0.0.1:&lt;포트&gt;/_studio/bootstrap/&lt;토큰&gt;</code> 주소를 브라우저에서
        여세요.
      </p>
      <p>
        이 주소는 서버를 실행할 때마다 새로 만들어집니다. 서버를 다시 시작했다면 새로 출력된 주소를
        사용하세요. 터미널 세션은 서버가 계속 실행 중이면 그대로 남아 있습니다.
      </p>
    </FullPageState>
  );
}

/** 403 / 4403: the page was opened through a host name or origin the server does not allow. */
export function SessionForbidden() {
  return (
    <FullPageState title="허용되지 않은 주소로 접속했습니다 — 터미널에 출력된 주소로 다시 접속하세요" role="alert">
      <p>
        SSD Studio는 로컬 터미널을 여는 서버라서 <code>127.0.0.1</code> 또는 <code>localhost</code>와 서버 포트로
        연 페이지의 요청만 받습니다. 다른 호스트 이름, 포트, 프록시를 거친 주소로는 사용할 수 없습니다.
      </p>
      <p>
        <code>ssd-studio</code>를 실행한 터미널에 표시된 <code>/_studio/bootstrap/&lt;토큰&gt;</code> 주소를 그대로
        여세요.
      </p>
    </FullPageState>
  );
}
