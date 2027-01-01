# §11.0 Excel·DB 공통 데이터 계획

[아키텍처와 전체 계약 목록](architecture.md)

[Excel 전용 계약](architecture-excel.md) · [DB 전용 계약](architecture-db.md) · [모델별 평가 방법](local-planners.md)

## 화면의 대화 대상과 초안

DB와 Excel은 왼쪽 `StudioDock`을 공유한다. 접기와 드래그·방향키 너비 조절을 지원하며 좁은 화면에서는 위아래로 배치한다.
오른쪽 `StudioAgentPanel`은 헤더와 미연결 상태를 표시한다. `useStudioAgentPicker`는 프로젝트·Workspace와
소스 또는 통합 문서 ID로 대화 범위를 정한다. 작업 시작 시 Workspace와 당시 선택된 Provider를 고정하고
다음 렌더링 전에도 사용자 전환을 막는다. Provider 없이 직접 SQL을 시작한 경우에는 Workspace만
고정하며 사용 가능한 Provider가 생기면 기존 선택 규칙으로 대화 패널을 표시한다.
`StudioDraftProvider`는 같은 범위에서 Provider를 바꿔도 입력 초안을 유지한다. 대화는 같은 세션에서 이어 가며 Excel 자동 승인과 값 공유는 초기화한다. 결과 값 공유를 켠 채 요청한 대화는 새 Provider에게 기존 값 전달을 허용하기 전까지 메시지 전송과 압축을 차단한다. 새 대화를 열면 이 이력과 동의도 초기화한다. `AgentChat`만 초안을 구독한다.

## 대화 격리

`/excel-agent`와 `/db-agent`는 각각 `auth.protect(AgentDispatcher(hub))`로 마운트한다.
`PlannerHub`는 AgentHub의 수명 관리를 공유한다. 세션은 Studio·프로젝트·Workspace별로 Provider 앱들이 공유하는 메모리에만 두고
`WebToolProfile(isolated_read_only=True)`에 각 Studio의 계획 도구 하나만 등록한다.
Codex는 격리된 동적 도구를 지원하는 CLI에서만 사용한다. Claude는 전용 임시 디렉터리에서
CLI 세션 저장을 끄고 두 번째 요청부터 메모리 대화 기록을 전달한다. Claude 기본 도구,
외부 MCP, 사용자·프로젝트 설정 파일의 도구 및 대화형 도구를 열지 않는다.
Claude와 Codex는 공통 카탈로그에서 선택한 모델 ID를 요청에 명시하고 확인할 수 없으면 중단한다.
Claude는 게이트웨이 모델과 CLI 별칭을 유지한다. Local LLM과 OpenAI 호환은 웹·대화형 도구를 끈다.

## 모델과 계획 검증

14~24B Local LLM을 설계 기준으로 삼고 7~8B는 기본 호환, 27~32B는 복합 작업 권장 대상으로 본다.
모델 크기로 성공률을 보장하지 않는다. 도구 호출, 한국어 이해, 구조화 출력과 문맥 길이는 별도 평가한다.
합성 데이터용 `benchmarks/planner_eval.py`는 기본적으로 오프라인 재생만 한다. 명시적 Local 평가에서는
부모 도구 호출과 연결된 자식 세션의 도구 호출을 나눠 기록한다. 자식 기록이 없으면 합계를 미상으로 둔다.
제공자가 보고한 부모 토큰 사용량과 자식 대기를 포함한 경과 시간을 구분한다.
서버 서비스는 모델·UI와 독립적으로 계획을 검증한다. 각 Studio는 고정된 단일 도구를 사용하며
선택 인자는 생략하도록 스키마에서 제목·기본값·null 대안을 줄인다. 실제 입력은 엄격하게 검사한다.
JSON·필드 오류와 반복 호출 제어는 agent-loom에 맡기고 서비스 오류는 코드와 짧은 안내,
필요하면 허용 범위의 이름 후보만 전달한다. 조건을 삭제하거나 위험한 작업을 자동 재시도하지 않는다.

- query는 columns(명시할 때 1~64개), conditions(AND), any_of(AND 배열들의 OR)를 사용한다.
  두 조건 묶음 사이는 AND이며 합계 12개 이하다. 조건은 column, op(eq/ne/gt/gte/lt/lte/contains),
  value다. 문자열·숫자를 구분하고 DB 날짜는 날짜형 메타데이터와 YYYY-MM-DD를 모두 확인한다.
  DB 조건의 JSON 정수는 그대로 사용한다. DB 계획 도구에 도착한 소수는 원문을 Decimal로 읽어
  float를 거쳐 다른 십진값이 되면 거부한다. 부동소수점으로 받은 값은 정수부나 유효 숫자가 15자리를
  넘으면 거부한다. 정밀 소수는 사용자가 SQL 편집기의 숫자 파라미터에 직접 입력한다.
  Excel의 빈 셀과 빈 문자열은 eq/ne 빈 값 비교에서 같고 정렬 시 마지막에 두며 숫자 집계에서 제외한다.
  aggregate(count/sum/avg/min/max)는 columns 대신 쓰며 count 외에는 숫자 measure가 필요하다.
  group_by는 단일 열이다. order_by는 원본 열, 집계 시 생략하면 집계값을 정렬한다.
  order는 asc(정렬 키 지정 시 기본값) 또는 desc다. limit은 1~1000개 결과를 정렬 후 제한한다.
  검색과 실행을 구분한다. 후보는 정확 일치를 우선하며 유사한 이름을 자동 대입하지 않는다.
- Excel은 열 이름 대신 기존 주소 표현도 허용한다. 정렬은 출력 열 또는 집계값·그룹 열 기준이고
  복수 시트는 결합 후 적용한다. 차트도 같은 규칙을 사용한다. 빈 값은 마지막, 동점은 입력 순서다.
  전체 정렬은 200만 셀과 텍스트 1,600만 자까지, limit 정렬은 가장 긴 N개 행 기준 같은 문자 한도를 둔다.
  읽기 전용 columns/query/차트 미리보기에서
  적용 시트가 하나 또는 이전 표이면 sheet를 생략할 수 있다. 문서 변경 대상은 생략할 수 없다.
  columns에 sheets를 주면 지정한 시트 모두에서 유일한 공통 이름만 반환한다. columns와 sheets의
  terms(1~12개, 각 1~128자)는 허용된 이름을 검색한다. offset과 next_offset은 모델 요약(최대 100개)용이다.
  검색 결과를 후속 조회나 범위 재지정으로 권한을 넓히는 데 쓸 수 없다.
- Local 도구 호출 가능 환경에서만 같은 단일 도구의 review 작업(instruction 한 개)으로
  독립적인 메타데이터 조사·검토를 같은 모델의 별도 컨텍스트에 위임할 수 있다. 일반 조회는 직접 처리한다.
  자식은 실행 시 고정한 범위의 메타데이터 전용 도구만 사용한다. 결과 행·문서 변경·SQL 초안·다른 모델·
  재위임·셸·파일·웹을 허용하지 않는다. 부모가 짧은 검토 결과를 참고하고 최종 계획은 똑같이 검증한다.
  ExcelService.invalidate_auto(session_id)는 review도 다른 탐색처럼 앞선 자동 변경 권한을 취소한다.
  review 안내는 Local의 도구 설명에만 포함한다. agent-loom의 Tool.timeout_for는 이 작업에만
  별도 도구 타이머를 두지 않는다. 부모·자식 Run 제한과 자식 메타데이터 도구별 시간 제한은 유지한다.
  Loop 런타임은 같은 실행의 이전 단계에서 쓴 호출 ID를 재사용하면 새 ID로 기록한다.
  한 응답 안의 중복은 거절한다. UI는 기존처럼 같은 ID의 재전송을 무시한다.
  일반 Studio의 위임 지침은 위임 기능이 실제 제공되는 범위에서 독립 조사와 검증을 우선 위임한다.
