# AGENTS.md

## 구조

- 구조와 모듈 간 계약은 `docs/architecture.md`가 기준이다. 인터페이스를 바꾸기 전에 문서를 먼저 고친다.
- SSD Studio는 `../agent-loom`에 단방향으로 의존한다. agent-loom 코드를 복사하지 않는다. 범용 기능이 필요하면 agent-loom에 추가한다.
- `src/ssd_studio/services`, `terminal`, `safety`는 `agent_*` 패키지와 FastAPI를 import하지 않는다.
- 구현되지 않은 기능을 UI나 프롬프트에서 동작하는 것처럼 표시하지 않는다.

## 검증

- `uv run pytest`, `uv run ruff check .`, `uv run ruff format --check .`, `uv run pyright`
- `npm --prefix frontend run typecheck`, `npm --prefix frontend test`

## 커밋 규칙

- 커밋 전 변경분 리뷰를 수행한다. Critical/Major 지적이 없을 때 커밋한다. 문서·설정·주석만 변경된 커밋은 생략할 수 있다.
