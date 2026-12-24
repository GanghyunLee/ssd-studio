# AGENTS.md

## 구조

- 구조와 모듈 간 계약은 `docs/architecture.md`가 기준이다. 인터페이스를 바꾸기 전에 문서를 먼저 고친다.
- SSD Studio는 `../agent-loom`에 단방향으로 의존한다. agent-loom 코드를 복사하지 않는다. 범용 기능이 필요하면 agent-loom에 추가한다.
- `src/ssd_studio/services`, `terminal`, `safety`는 `agent_*` 패키지와 FastAPI를 import하지 않는다.
- 구현되지 않은 기능을 UI나 프롬프트에서 동작하는 것처럼 표시하지 않는다.

## 검증

- **비용 주의** SSD Studio에서 실제 Codex 요청은 반드시 `gpt-6.2-sol`로만 실행한다. Astra는 사용하지 않는다. SDK·CLI 기본값, 브라우저에 저장된 모델 선택을 신뢰하지 않는다.
- 실요청 전에 런타임의 모델과 요청 본문의 `options.model`이 모두 `gpt-6.2-sol`인지 확인한다. Sol이 없거나 확인할 수 없으면 실호출을 중단하고 모의 테스트를 사용한다. 다른 모델로 자동 전환하지 않는다.
- Claude 실사용 테스트도 최저 등급인 **Haiku만** 허용한다. Studio에서 설정한 뒤 요청을 보내기 직전에 실제 모델 ID가 Haiku인지 확인한다. 기본값이나 자동 선택에 맡기지 않는다. Haiku를 확인할 수 없으면 실호출하지 않는다. Sonnet·Opus로 대체하지 않는다.

- `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`
- `npm --prefix frontend run typecheck`, `npm --prefix frontend test`

## 커밋 규칙

- 코드 리뷰 요청과 커밋 전 변경분 검토는 반드시 새 컨텍스트의 서브에이전트에 맡긴다. 직접 검토로 대체하지 않는다. 문서·설정·주석만 변경된 커밋은 별도 리뷰 요청이 없으면 검토를 생략할 수 있다.
- 리뷰 목적과 관련 경로만 전달한다. 서브에이전트는 변경분과 호출부를 읽기 전용으로 검토하고 심각도, 파일과 줄, 발생 조건, 영향, 수정안을 보고한다.
- 위임할 수 없거나 리뷰가 완료되지 않으면 사유를 알리고 커밋하지 않는다. 수정분도 새 컨텍스트의 서브에이전트가 재검토하고 Critical/Major 지적이 모두 해소된 뒤에만 커밋한다.
