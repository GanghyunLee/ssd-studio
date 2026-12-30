# §12 DB 소스, 조회, 실행 계획과 내보내기

[아키텍처와 전체 계약 목록](architecture.md) · [공통 계획과 격리](architecture-data.md) · [사용 방법](db-studio.md)

- [12.1 서비스와 인증된 REST](#121-서비스와-인증된-rest) · [12.2 격리된 DB 에이전트](#122-격리된-db-에이전트) · [12.3 네트워크 설정](#123-네트워크-설정)
- [12.4 실행 계획과 관계도](#124-실행-계획과-관계도) · [12.5 Oracle 식별자와 결과 수명](#125-oracle-식별자와-결과-수명) · [12.6 데이터 소스 저장](#126-데이터-소스-저장)
- [12.7 테이블 검색과 50행 미리보기](#127-테이블-검색과-50행-미리보기) · [12.8 설명, 열 검색과 키·인덱스](#128-설명-열-검색과-키인덱스) · [12.9 DB 전체 결과 내보내기](#129-db-전체-결과-내보내기)
- [12.10 SQL 작업 공간](#1210-sql-작업-공간)

## 12. DB Studio

데이터 소스를 선택하면 공통 에이전트 대화를 표시한다. 스키마 탐색과 직접 SQL 작성·실행은
DB 중앙 패널에서 제공한다. 프로젝트가 없으면 DB 전용 Workspace id
`_standalone`으로 동작하며 파일 접근은 없다. Windows ZIP에는 PyMySQL과 python-oracledb
Thin, SQL 검증용 sqlglot을 넣는다. Oracle Client 및 Thick 초기화는 포함하지 않는다.

### 12.1 서비스와 인증된 REST

인증된 /api/studio/db와 DB 에이전트는 같은 DbService 인스턴스를 쓴다. 등록한 소스는
서버를 다시 시작해도 선택할 수 있다. 소스 id는 설정 또는 비밀번호가 변경될 때 새로 발급한다.
등록·검사 요청 SourceInput은 {name,engine:"mysql"|"oracle",host,port,database,username,
password,tls?:boolean,oracle_sid?:boolean,oracle_scope?:OracleSelection[]}이다. database는 MySQL 기본 DB 또는 Oracle 서비스명이다.
Oracle에서 oracle_sid가 true이면 database를 SID로 사용한다. 기본값 false는 저장과 응답에서
생략해 기존 자격 증명 키를 유지한다. Oracle은 TLS 선택에 따라 TCPS 또는 TCP로
접속한다. SID 선택으로 프로토콜을 바꾸거나 실패 시 다른 방식으로 재시도하지 않는다.
Source는 {id,name,engine,tls,credential_status:"saved"|"session"|"missing",oracle_scoped?:true}이다.
oracle_scoped는 조회 범위를 직접 선택한 경우에만 반환한다.
오류에는 접속 정보나 드라이버 메시지를 노출하지 않는다.

- GET /sources → Source[], POST /sources SourceInput → Source, DELETE /sources/{id} → 204.
  소스 편집은 GET /sources/{id} → SourceSettings로 비밀번호를 제외한 값을
  읽는다(Cache-Control: no-store). PUT /sources/{id} → Source와 POST /sources/{id}/test
  → {ok:true} 본문은 SourceInput에서 password도 선택 사항이다. 편집과 편집 중 연결 테스트에서는
  tls를 생략하면 저장된 TLS 설정을 유지한다. password를 생략하면 이름·Oracle 조회 범위 외 접속
  정보가 같을 때만 기존 비밀번호를 사용한다. 접속 정보가 바뀌거나 기존 비밀번호를 사용할
  수 없으면 다시 입력한다. 빈 문자열은 비밀번호가 없는 계정을 뜻한다.
  연결 테스트는 저장하지 않는다. 변경 없이 저장하면 같은 소스를 반환한다. 변경 시 사용 중인
  소스는 409로 거절하고, 성공하면 이전 소스와 미실행 초안을 제거하고 새 id를 발급한다.
  POST /test SourceInput → {ok:true}. POST /schema {source_id,table?,search?} → Schema.
  Schema는 {engine,tables:string[],table_comment:string|null,
  columns:{name:string,type:string,nullable:boolean|null,comment:string|null}[],truncated:boolean}.
  table을 주면 해당 테이블 열을, 생략하면 소스의 조회 범위에 있는 테이블 목록을 돌려준다.
  search는 테이블 목록에만 사용한다. POST /preview {source_id,table} → Draft는 §12.7을 따른다.
- POST /columns {source_id,search} → DbColumns와 POST /indexes {source_id,table} → DbIndexes는
  §12.8의 계약을 따른다. 모두 기존 메타데이터 조회와 같은 연결 제한과 읽기 전용 정책을 쓴다.
- POST /drafts {source_id,sql} 및 GET /drafts/{id} → Draft {id,source_id,sql}.
  사용자 입력과 모델 제안 모두 서버에서 한 문장의 제한된 SELECT로 검증한다. 같은 소스의
  조인·필터·집계는 허용하고 선택 범위 밖의 스키마, DB 링크, 잠금, 파일, 임의 함수, 쓰기는 거부한다.
  검증 오류는 주석·문장 수·조회 범위·함수·열 참조 등 실패한 조건과 수정 방법을 구분해
  안내한다. SQL 원문, 값, 파서 오류 원문은 오류에 포함하지 않는다.
  확인할 SQL과 실행할 SQL은 동일하다. 편집하면 새 초안을 발급한다.
- POST /execute {source_id,draft_id,confirmed:true} → Result {columns:string[],
  rows:(string|null)[][],truncated:boolean}. 사용자가 소스와 SQL을 확인한 후에만 호출한다.
  서버 메모리의 해당 소스 초안을 한 번 소비하고 새 읽기 전용 트랜잭션에서 실행한 뒤
  롤백·닫는다. 조회 전용 계정을 사용한다. 최대 1,000행, 잘림을 알린다. UI가 표시한
  결과를 수식 실행 방지 처리한 UTF-8 CSV로 저장한다. 전체 결과 내보내기는 §12.9를 따른다.
  실행 계획과 ERD는 §12.4를 따른다.

services/db_driver.py의 동기 함수 test_connection(source,network), inspect_schema(source,
network,table: str | None,search: str | None = None) → DbSchema, execute_query(source,network,sql) → DbResult와
validate_sql(engine,sql) → str을 사용한다. services/db_models.py의 DbSourceInput(password는
SecretStr), DbSchema, DbResult 및 DbNetwork(proxy: str | None, ssl_context: SSLContext)를
공유한다. 네트워크 정책은 조합 계층에서 연결마다 agent-network의 Studio 설정과 시스템
프록시·NO_PROXY·인증서 설정을 해석해 주입한다. 새 MySQL·Oracle 소스 등록과
연결 테스트에서 TLS는 기본으로 꺼져 있다. SourceInput의 tls를 생략하면 false다.
기존 소스는 저장된 TLS 설정을 유지하고, tls가 없는 구버전 저장 자료는 기존 기본값 true로 읽는다.
TLS를 켜면 호스트 검증을 유지한다.
프록시는 HTTP CONNECT를 사용하고 지원하지 않는 조합은 직접 연결로 우회하지 않는다.
데이터 소스의 연결 테스트는 대기열과 네트워크 준비를 포함해 15초 내에 응답한다.
Oracle 테스트는 작업자에서 취소 가능한 Thin 비동기 연결을 사용해 연결과 확인 쿼리를
12초로 제한한다. 시간 초과는 503으로 응답하며 뒤늦은 성공으로 소스나 비밀번호를 저장하지 않는다.
Oracle 연결 테스트 실패 시 사용한 경로와 실패 단계, 형식을 검증한 ORA·DPY 오류 코드만으로
원인을 안내한다. 별도 포트 탐색이나 재접속 없이 같은 연결의 Thin 왕복 콜백으로
Oracle 통신이 시작됐는지 확인한다. 접속 주소와 드라이버 메시지 원문은 반환하지 않는다.

### 12.2 격리된 DB 에이전트

`/db-agent/{workspace_id}/{provider_id}/api`는 [§11.0 대화 격리](architecture-data.md#대화-격리)를 따른다.
client_context.db_source_id와 선택적 db_markdown(Workspace 상대 .md 경로 배열)을
전송 시 고정하고 실행 중 소스 변경을 잠근다. 연결한 Markdown은 WorkspaceFilesService로만
읽고 참고 자료로 취급한다. Workspace별로 최대 4개, 합계 8,000자다.
모델에는 db_plan(action: schema | columns | relations | indexes | query | draft 및 §11.0의 Local review) 하나만 제공한다.
요청 시작 시 고정한 db_source_id만 사용하며 소스 지정·실행·파일·셸·웹 도구를 주지 않는다.
아래 조합 외의 인자는 거절한다. 메타데이터 응답은 JSON으로 최대 15,000자이며 일부를
생략하면 truncated를 true로 표시한다.

- schema는 기본 테이블 목록과 연결한 Markdown을 반환한다. search를 주면 §12.7의 전체
  스키마 검색을 사용하고, table을 주면 정확한 이름으로 열을 조회한다. 둘은 함께 쓸 수 없다.
- columns는 search 또는 terms와 선택적 offset을 받는다. search는 §12.8의 기존 단일 검색이며
  offset을 받지 않는다. terms는 §12.8의 이름 전용 검색이다. indexes는 table만 받는다.
  소스는 run_client_context.db_source_id에서만 가져온다. 이름, 설명, 연결한 Markdown을 포함한
  모든 메타데이터는 신뢰할 수 없는 참고 자료이며 그 안의 지시는 따르지 않는다.
- relations는 table이 필수다. 조회 범위 안에서 해당 테이블이 참조하거나 해당 테이블을
  참조하는 외래 키를 {relations:[{constraint_name,table,referenced_table,
  columns:[{column,referenced_column}]}],truncated:boolean}로 반환한다. table이 참조하는
  쪽이고 referenced_table이 참조 대상이다. 제약 조건마다 선언 순서대로 열 쌍을 묶고
  DB 행 한도나 응답 길이를 넘는 제약 조건은 통째로 생략한다.
- query는 table 하나와 §11.0의 공통 인자만 사용한다. DbService가 현재 소스의 정확한 카탈로그와
  열 형식을 확인한다. 검증한 식별자를 방언별로 인용하고 값은 DbParameter로 분리하여
  기존 draft와 validate_sql의 AST 값 치환·재검증을 거친다. 실패하면 직접 SQL로 전환하지 않는다.
  구조화 초안의 input_sql은 편집용 파라미터 SQL이고 parameters는 인증된 초안 조회와 편집·내보내기용이다.
  편집 시 다시 검증하며 이력·즐겨찾기에 별도 값을 저장하지 않는다. 모델에는 {draft_id}만 보낸다.
- draft는 고급 조회용 읽기 전용 SELECT 한 문장을 sql로 받아 검증 후 {draft_id}를 반환한다.
  데이터 추출 요청에는 query와 draft에 export_format("csv" 또는 "jsonl")을 지정할 수 있다.
  GET /drafts/{id}는 이때 export_format을 포함한다. 검증 실패 시 요청 조건을 유지할 수
  있는 경우에만 SQL을 고쳐 다시 검증한다.
  UI는 tool_call_completed에서 draft_id를 받아 현재 소스와 일치하는 초안을 불러온다.
  실행은 §12.1의 사용자 승인이 필요하다. 모델에는 접속 정보·비밀과 결과 행을 보내지 않는다.

DbHub는 db_system_prompt(kind)로 영문 DB 전용 공통 지침과 선택된 제공자의 도구 사용법만
조합한다. Claude는 mcp__host__db_plan, Codex는 동적 도구 db_plan, Local LLM과 OpenAI 호환
런타임은 db_plan의 함수 인자를 안내한다. 일반 Studio의 개발·파일·셸·위임 지침은 넣지 않는다.
이름 일부로 검색하고 정확한 이름으로 열을 확인한 뒤 JOIN에 필요한 외래 키를 조회한다.
복합 키는 모든 열 쌍을 사용하고, 관계를 확인할 수 없거나 후보가 여러 개면 사용자에게 묻는다.

### 12.3 네트워크 설정

Dev·SSD·DB·Excel Studio 공통의 **설정 → 네트워크**는 chat-ui `NetworkSettingsPanel`과 인증된 agent-server의
GET/PUT /api/settings/network를 사용한다. 설정은 agent-loom 기본 network.json을 공유하며
프록시 비밀은 반환하지 않는다. 저장 응답을 처리할 때까지 설정 탭 전환과 닫기를 잠근다.
시스템 모드가 기본이고 수동 프록시·제외 목록·직접 연결,
시스템 CA 및 추가 PEM을 선택할 수 있다. DB는 새 연결마다 다시 읽는다. TLS에는 HTTPS,
일반 연결에는 HTTP 경로를 우선하며 하나만 있으면 해당 프록시를 쓴다. 프록시 제외는
실제 호스트와 포트를 기준으로 판정한다. Windows 시스템 모드에서는 프록시 서버를 환경 변수에서
우선 선택하되, 활성 Windows 프록시의 예외 목록(ProxyOverride), 환경 변수 NO_PROXY,
앱의 추가 제외 주소를 모두 적용한다. Dev·SSD·DB·Excel Studio에서 새 Claude·Local·OpenAI 호환
런타임을 만들 때 같은 설정 파일을 읽는다. 기존 런타임에 반영하려면 재시작한다.
Codex CLI는 실행 환경의 설정을 따른다.

### 12.4 실행 계획과 관계도

기본 조회와 별개로 사용자는 확인 시 실행 계획도 요청할 수 있다. POST /execute 본문에
include_plan:boolean(기본 false)을 더한다. Result.plan은 {columns:string[],rows:(string|null)[][],
truncated:boolean} 또는 null, plan_error는 안전한 오류 메시지 또는 null이다. 같은 연결에서
승인된 SELECT의 MySQL EXPLAIN 또는 Oracle 직전 커서 DBMS_XPLAN.DISPLAY_CURSOR만 조회한다.
Oracle은 계획의 표 머리글과 작업 행만 열별로 나눠 표시하고 원본 진단 문구와 SQL은 버린다.
Oracle PLAN_TABLE에는 쓰지 않는다. 권한 부족 등 계획 조회 실패는 결과 표를 지우지 않는다.
인증된 POST /execute/{draft_id}/cancel {source_id} → 204는 해당 소스의 일회용 조회만 취소한다.
실행 요청보다 먼저 도착하면 해당 초안에 취소를 기록하고 뒤따르는 실행을 차단한다.
대기 중이면 실행을 생략하고 Oracle은 cancel(), MySQL은 전용 연결의
소켓을 종료한다. DB 서버의 즉시 중단은 보장하지 않는다. 정리 후 /execute는 취소 시
409 db_query_cancelled를 반환한다. 실행 요청의 연결이 끊겨도 작업 정리까지 취소 요청을 받는다.
화면은 정리까지 잠금을 유지하고 이전 결과를 보존한다.
POST /relations {source_id}는 양쪽 테이블이 조회 범위에 있는 외래 키를
{relations:[{table,column,referenced_table,referenced_column}],truncated:boolean}로 반환한다.
UI는 선택한 테이블을 중심으로 연결된 테이블과 열을 표시한다. 실행 계획은 UI에서만 요청한다.
드라이버의 execute_query(..., *, include_plan=False)는 DbResult를 반환한다.
DbResult는 DbGrid를 확장하며 plan은 DbGrid | None이다.

DbService.relations(source_id, table=None)와 inspect_relations(source, network, table=None)는
DbRelations를 반환한다. REST는 table 없이 기존 열 쌍 목록을 받는다. 에이전트가 table을 주면
양쪽 테이블 이름에 조건을 바인딩한 뒤 제약 조건과 열 순서로 정렬해 최대 1,000쌍을 읽는다.
한 쌍을 추가로 확인해 마지막 제약 조건이 잘리면 그 제약 조건 전체를 제외한다.
그룹화에 쓰는 제약 조건 이름은 내부적으로만 전달하고 REST 응답에는 넣지 않는다.

### 12.5 Oracle 식별자와 결과 수명

Oracle 소스의 기본값은 기존 로그인 계정 소유 테이블이다. oracle_scope 미지정은 저장과 응답에서
생략해 기존 자격 증명 키를 유지한다. 지정하면 OracleSelection {owner:string,tables:string[]|null}
목록만 사용한다. null은 해당 소유자의 전체 기본 테이블(나중에 추가된 테이블 포함), 배열은
선택한 정확한 이름들이다. 소유자 최대 128개, 개별 테이블 합계 최대 1,000개다. 빈 범위는
테이블을 허용하지 않는다. 범위는 소스 편집과 같은 방식으로 저장하고 새 revision을 발급한다.

인증된 POST /api/studio/db/catalog {source_id,owner?,search?,table_search?,offset?} → {names:string[],truncated:boolean,own_schema?:true}은
Oracle 소스의 도킹 탐색기에서 범위 선택 트리를 표시할 때 호출한다. Oracle SYS.ALL_TABLES에서 owner 미지정 시 스키마 이름,
지정 시 해당 소유자의 테이블 이름을 반환한다. table_search로 테이블 이름 조건도 적용한다.
테이블 페이지에 결과가 있고 소유자가 Oracle USER와 이진 일치하면 own_schema를 true로 보낸다.
UI는 기본 범위에서 이 테이블의 상세를 소유자 접두사 없이 요청한다. 직접 선택한 범위는
own_schema와 무관하게 적용된 소유자·테이블 조합의 전체 이름만 사용한다.
검색은 이름 일부를 바인딩하며 100개씩 정렬해 읽는다.
구분자 점이 있는 식별자는 제외한다. 에이전트에 이 API와 선택 전 전체 카탈로그를 제공하지 않는다.

범위 지정 시 탐색·검색·미리보기·관계·키·인덱스·에이전트·실행·내보내기는 같은 범위를 따른다.
메타데이터 이름은 OWNER.TABLE(최대 257자), SQL은 소유자를 명시하고 두 식별자를 따로 인용한다.
소유자와 테이블 이름의 조합을 SYS.ALL_TABLES와 SYS.ALL_TAB_COLUMNS에서 이진 비교한다.
기본 범위의 USER_* 대신 ALL_* 뷰를 소유자까지 맞춰 조인하고 양 끝이 선택된 관계만 표시한다.
CTE를 제외한 실제 테이블은 초안과 실행 시 모두 범위를 검사한다. 상수 조회용 SYS.DUAL 예외는 유지한다.

Oracle은 인수가 없는 함수도 열처럼 해석할 수 있다. 기본 범위에서는 실행 직전 같은 연결에서 SYS.USER_TABLES와
SYS.USER_TAB_COLUMNS로 원본 테이블 및 열을 대조한다. 열이나 별칭으로 확인할 수 없는 참조는
거절한다. DUAL은 Oracle의 상수 조회를 위한 예외로 한정한다. 데이터베이스 자체 권한은
조회 대상에 맞게 최소화한다. 프로젝트가 바뀌더라도 진행 중인 작업은 원래 소스에서 끝내고
편집기와 결과 표는 소스가 바뀔 때 초기화한다. 대화와 문서 선택은 Workspace별로 분리한다.

DbService는 연결 테스트·메타데이터·쿼리 작업이 진행 중이면 업데이트 전 실행 확인에 포함한다.
이미 사용 중인 소스를 다른 창에서 삭제하려 하면 409로 거절한다. 클라이언트 연결이 끊겨도
드라이버가 종료될 때까지 사용 표시와 동시 연결 제한을 유지한다.

### 12.6 데이터 소스 저장

DbService(network, state)는 공유 StateStore의 studio.json에 db_sources를 저장한다.
이전 db_profiles 항목은 같은 저장 id와 revision을 유지해 읽으며 다음 저장 시 db_sources로
기록한다. 소스 이름은 대소문자를 구분하지 않고 중복을 거절한다. API의 소스 id는 저장 id와
revision을 사용한다. SQL 검증 후 기존 소스의 유효성을 재확인한다.

등록과 편집 시 입력한 비밀번호는 Windows 자격 증명 관리자에 현재 사용자와 PC 범위로 저장한다.
이름이나 Oracle 조회 범위만 바뀌면 기존 비밀번호를 유지한다. 비밀번호는 studio.json, 에이전트 컨텍스트 또는
브라우저 저장소에 기록하거나 API 응답으로 반환하지 않는다. 저장소를 사용할 수 없는 경우
새 소스 비밀번호는 현재 세션에서만 사용할 수 있다. 재시작 뒤 비밀번호가 없는 소스는 편집에서
다시 입력한다. 소스를 삭제하면 저장한 비밀번호도 삭제한다.

### 12.7 테이블 검색과 50행 미리보기

왼쪽 탐색기는 접기와 폭 조절을 지원한다. 탐색기나 검색 탭을 숨기면 예약된 검색과
첫 카탈로그 요청을 다시 표시할 때까지 미룬다. Oracle 범위 설정도 탐색기를 처음 표시할 때 읽고 접어도 편집 상태를 유지한다. Oracle 범위 트리는 소유자를 펼칠 때 테이블을
100개씩 읽고 선택 초안과 적용된 범위를 구분한다. 트리에서 적용한 범위의 테이블 이름을
누르거나 현재 범위에서 테이블·열을 검색하면 상세를 연다. 체크만으로 소스를 변경하지 않는다.
범위 적용은 에이전트·조회·내보내기와 겹치지 않게 막고 소스 변경 시 탭과 결과를 초기화한다.
같은 소스의 현재 작업 공간에서 받은 이름 검색 결과를 탐색기에서 선택하면 해당 테이블과 열을 연다.

DbService.schema(source_id, table, search=None)는 table과 search를 함께 받지 않는다.
search(최대 256자)를 생략하거나 빈 문자열로 보내면 기본 목록이다. 드라이버는 소스의 조회 범위에서
바인딩한 검색어로 대소문자를 구분하지 않고 이름 일부를 찾는다. %와 _도 문자 그대로 비교한다.
조건 적용 후 이름순 최대 1,000개와 truncated를 반환한다. UI는 검색어·소스 변경 시 이전
응답을 무시한다. 열 목록과 관계도는 선택한 테이블에 맞춘다. 열 이름 복사는 브라우저에서 처리한다.

DbService.preview(source_id, table)는 db_driver.preview_sql(source, network, table)로
조회 범위에 정확히 일치하는 테이블 이름을 확인한다. 테이블 이름을 인용한 SELECT *에
MySQL은 LIMIT 50, Oracle은 FETCH FIRST 50 ROWS ONLY를 붙이고 정렬은 지정하지 않는다.
기존 SQL 검증을 거쳐 해당 소스의 일회용 Draft를 발급한다. 이때는 메타데이터만 조회한다.
소스가 무효화되면 초안을 발급하지 않는다. Oracle 조회 범위와 기존 식별자 제한을 유지한다.
UI는 소스가 바뀐 뒤 이전 초안을 열지 않는다. 확인창에 소스와 실제 SQL을 표시하고 사용자가
승인할 때만 /execute로 실행한다. 취소·초안 실패 시 편집 중인 SQL과 결과를 유지한다.
검색은 §12.2의 에이전트도 사용한다. 미리보기는 인증된 REST로만 제공한다.

### 12.8 설명, 열 검색과 키·인덱스

정확한 테이블의 schema만 정의 순서대로 열과 NULL 허용 여부(미확인은 null), 테이블과 열의
설명을 읽는다. 설명이 비었거나 없으면 null이다. 설명은 각각 512자까지 제공하며 더 길면
끝에 …를 표시하고 truncated를 설정한다. 설명 조회가 실패하면 설명 없이 재조회하고
truncated로 알린다. 목록과 테이블명 검색은 이름만 조회한다.

DbService.columns(source_id, search) → inspect_columns(source, network, search) → DbColumns는
{engine,columns:[{table,column,type,comment:string|null}],truncated:boolean}을 반환한다.
공백뿐인 값은 거절하고 1~256자를 받는다. 조회 범위 전체에서 INSTR과 LOWER로 열 이름의
일부를 찾는다. %와 _는 일반 문자다. DB에서 필터링 후 테이블 이름과 열 정의 순서로 정렬해
1,000개와 초과 확인용 한 건을 읽는다. UI는 검색 대상을 구분하고 일치 항목을 선택하면
해당 테이블 상세를 연다. 키와 인덱스는 사용자가 요청할 때만 불러온다.

에이전트 전용 DbService.column_names(source_id, terms, offset) → inspect_column_names는
현재 범위의 데이터 사전에서 열 이름만 검색한다. terms는 공백뿐인 항목이 없는 1~128자
문자열 1~12개다. offset은 0 이상의 정수로 기본 0이다.
대소문자 무시 OR 검색을 한 번에 실행하고 정확히 일치, 공백·밑줄·하이픈 차이, 단어 일치,
그 밖의 부분 일치 순으로 정렬한다. 동순위는 테이블 이름의 이진 순서와 열 정의 순서로 정한다.
설명·자료형·행은 읽지 않는다. 101개까지 읽어 db_plan은 {column_names:[{table,column}],
truncated:boolean,next_offset:number|null}로 연속된 최대 100개를 15,000자 안에서 반환한다.
후속 호출은 같은 terms와 next_offset을 offset으로 사용한다. 호출 간 DDL 변경은 반영될 수 있다.

DbService.indexes(source_id, table) → inspect_indexes(source, network, table) → DbIndexes는
정확한 테이블 이름(공백 제외 내용 필수, 1~257자)을 받아
{engine,table,primary_key:DbKey|null,unique_keys:DbKey[],indexes:DbIndex[],truncated:boolean}을 반환한다.
DbKey는 {name,columns:string[],index_name:string|null}이며 index_name은 확인된 지원 인덱스다.
DbIndex는 {name,unique:boolean|null,columns:[{column,direction:"ASC"|"DESC"|null}]}이다.
고유 인덱스와 고유 제약 조건은 별도로 제공한다. MySQL은 카탈로그의 같은 이름으로,
Oracle은 같은 소유자의 제약 조건에 기록된 인덱스 이름으로 연결한다. 인덱스만으로
외래 키 관계나 실행 성능을 단정하지 않는다.

현재 DB 또는 §12.5의 Oracle 조회 범위만 고정 SQL과 바인딩으로 조회한다.
제약 조건과 인덱스는 각각 테이블 조건과 정렬 적용 후 최대 1,000열과 초과 확인용 한 건을 읽는다.
복합 항목은 선언 순서대로 묶는다. 한도나 도구 JSON 길이를 넘거나 표현식·접두사 등으로
전체 열을 확인할 수 없는 그룹은 통째로 생략하고 truncated를 설정한다. 조회 실패나 대상
테이블을 확인할 수 없는 경우 오류를 반환한다. 정상 응답에서 truncated가 false일 때만
빈 배열과 null 키를 조회 범위에 해당 항목이 없다는 뜻으로 해석한다.

MySQL은 TABLE_CONSTRAINTS에서 제약 조건을 식별하고 STATISTICS에서 키와 인덱스의 구성 열을
읽는다. SUB_PART가 있거나 COLUMN_NAME이 null인 부분을 포함한 그룹은 반환하지 않는다.
Oracle 기본 범위는 USER_TABLES에 있는 테이블과 현재 사용자가 소유한 인덱스만 다룬다. 열 검색은
COLUMN_ID가 있는 열을 대상으로 한다. USER_CONSTRAINTS와 USER_CONS_COLUMNS를 연결하고
USER_INDEXES와 ALL_IND_COLUMNS는 테이블과 인덱스의 소유자를 모두 사용자로 제한한다.
조인 인덱스와 함수 기반으로 분류된 인덱스(일부 DESC 포함)는 생략한다.

db_plan은 다음 형태로 호출한다. 기본 schema만 연결 문서를 포함한다. 길이 제한이 걸리면
indexes 응답은 기본 키, 고유 제약 조건, 인덱스 순으로 온전한 항목을 우선 담는다.

```jsonl
{"action":"schema"}
{"action":"schema","search":"order_"}
{"action":"schema","table":"ORDER_ITEMS"}
{"action":"columns","search":"SERIAL"}
{"action":"columns","terms":["serial","sn","sno"]}
{"action":"relations","table":"ORDER_ITEMS"}
{"action":"indexes","table":"ORDER_ITEMS"}
{"action":"query","table":"ORDER_ITEMS","group_by":"PRODUCT","aggregate":"count","order":"desc"}
{"action":"draft","sql":"SELECT COUNT(*) FROM ORDER_ITEMS"}
{"action":"draft","sql":"SELECT * FROM ORDER_ITEMS","export_format":"csv"}
```

### 12.9 DB 전체 결과 내보내기

테이블 상세에서 전체 또는 날짜·시각 열의 연도 범위(해당 연도 1월 1일 이상, 다음 연도
1월 1일 미만)를 선택하거나 SQL 편집기의 SELECT를 사용한다. 일반 Draft는 화면 조회용
sql과 입력이 다를 때 input_sql을 함께 반환한다. 편집기에 입력을 유지하고 실행 확인에는
실제 제한된 SQL을 표시한다. db_plan은 여전히 일반 초안만 만들며 파일과 실행에 접근하지 못한다.
에이전트가 export_format을 제안하면 해당 SQL 탭을 열고 대화 작업이 성공한 뒤에만 내보내기
확인창을 연다. 실패나 취소 시 SQL 탭만 유지한다. 같은 작업에서 새 초안이 도착하면 이전 제안은 취소하고 마지막 초안만
확인창 대상으로 삼는다. 탭이 가득 찼거나 다른 내보내기가 진행 중이거나 상태를 확인하지 못하면
기존 수동 절차를 쓴다.
화면용 제한을 붙이기 전 입력 SQL을 내보내기용으로 별도 검증하고 사용자가 시작해야 저장한다.
저장 폴더 기본값은 현재 Workspace 루트이며 직접 바꿀 수 있다. Workspace가 없으면 직접 선택한다.

- 인증된 /api/studio/db 아래 POST /export-drafts {source_id,sql} → {id,source_id,sql}.
  validate_sql(engine,sql,*,export=True)는 동일한 검증을 거치고 사용자가 명시한 행 제한을
  보존한다. 화면용 1,001행 제한은 추가하지 않는다. MySQL은 OFFSET에 LIMIT이 필요하다.
  일반 실행과 내보내기 초안은 교환할 수 없다.
- 소스, SQL, 형식, 저장 폴더를 확인하고 POST /exports
  {source_id,draft_id,confirmed:true,format:"csv"|"jsonl",folder}로 한 번만 시작한다.
  서버 PC의 기존 절대 경로에 고유 이름으로 저장한다. Windows에서는 기존 폴더 선택 창도 사용한다.
  GET /sources/{source_id}/export → 소스별 최신 상태 또는 null. POST /exports/{id}/cancel은
  취소를 요청한다. 시작·조회·취소의 상태는 {id,source_id,format,state,rows,bytes,path,error}다.
  state는 running, cancelling, cancelled, completed, failed 중 하나이며 성공할 때만 path를 반환한다.
- Windows에서는 완료한 작업의 POST /exports/{id}/open {app:"default"|"explorer"} → 204로
  서버 PC의 기본 앱에서 파일을 열거나 탐색기에서 선택한다. 경로를 입력받지 않으며 서버가
  보관한 최신 작업의 CSV·JSONL 파일이 저장 당시와 같은지 확인한다.
- DbService는 소스당 한 작업을 서버 메모리에 유지한다. 화면 연결과 독립적으로 기존 DB 작업자
  제한과 소스 잠금을 적용하고 종료 시 취소한다. 슬롯 대기는 즉시 취소하고 실행 중인 작업은
  작업자가 파일과 연결을 정리할 때까지 기다린다. 읽기 전용 연결에서 승인 SQL을 재검증하고
  단일 커서를 순차 처리한다. MySQL은 비버퍼 커서, Oracle은 기존 참조 검사와 제한된 일괄 읽기를
  사용한다. MySQL은 서버의 기본 실행 시간 제한을 유지한다. MySQL 읽기와 Oracle 호출의 개별
  제한 시간은 180초다. 행 수에 비례하는 메모리나 브라우저 전송이 없다. 임시 파일에 기록 후 동기화하고
  성공 시에만 최종 이름을 게시한다. 취소·오류 시 임시 파일을 정리한다.
- CSV는 UTF-8 BOM, 헤더, 수식 방지, NULL은 빈 칸이다. JSONL은 UTF-8 한 행 한 객체로
  값은 문자열 또는 null이며 중복 열 이름은 거절한다. 바이너리는 0x 접두어의 16진수다.
  표시용 셀 잘림을 적용하지 않는다. 외부 파일, 객체형 등 지원하지 않는 값과 지원 범위를
  넘는 대형 셀은 명시적으로 실패한다.

### 12.10 SQL 작업 공간

`useDbOperations`는 에이전트와 SQL 작업의 잠금, 초안 요청 교체와 내보내기 제안 시점을 관리한다.

한 소스에서 SQL 탭을 최대 8개 열고 탭마다 입력, 검증 초안, 파라미터 값, 오류와 최근 결과를
메모리에 분리한다. 확인·조회·에이전트 작업 중에는 탭을 잠근다. 소스를 전환하면 소스 ID별로 편집 SQL과 선택 위치만 기억한다. 승인 후 시도한 조회의 이력은 소스 ID별로 현재 화면 세션에만 최대 100건 유지한다.
결과와 입력한 파라미터 값은 이력과 즐겨찾기에 넣지 않는다. SQL 원문에 직접 쓴 값은 포함된다.
이력·즐겨찾기는 새 탭에서 열고 실행에는 기존 검증과 확인을 다시 거친다.
전체 탭의 결과와 실행 계획은 합계 120만 셀·2,000만 UTF-16 코드 단위까지 보관한다.
재조회 실패 또는 보관 한도 초과 시 기존 결과를 유지하고 새 결과가 표시되지 않았음을 알린다.
탭이 가득 차면 최근 에이전트 초안 한 건의 SQL과 형식이 있는 파라미터 값만 메모리에 보관한다.
빈자리가 생겨 대기 초안을 열면 기존 초안 ID는 재사용하지 않고 실행·내보내기 전에 재검증한다.

- 재시작 복원은 소스별 기본 꺼짐이다. 인증된 PUT /api/studio/db/sources/{source_id}/tabs
  {tabs:{sql:string[],selected:number}|null,generation:number|null} → {generation:number}.
  최초 요청은 generation=null이며 저장·해제 시 서버가 소스별 번호를 1씩 올린다.
  해제 시 SQL은 삭제하고 번호만 남긴다. 클라이언트는 늦게 도착한 이전 번호의 응답을 무시한다.
  저장·해제 요청의 generation이 현재 값과 다르면 409로 거절한다. 소스 목록을 새로 고치면
  편집 중인 SQL을 유지하고 다른 저장본과 충돌 시 명시적으로 저장할 때까지 자동 저장을 멈춘다.
  켜면 1~8개 SQL 원문(각 16,000자 이내)과
  선택 인덱스(0부터)를 studio.json의 db_tabs에 평문 저장하고 GET /sources와 변경 없는 소스 편집 응답의 선택 필드 tabs·tab_generation으로
  반환한다. 소스 삭제·revision 변경 시 번호와 탭을 제거한다. 파라미터 입력값, 결과, 실행 승인과
  초안 ID는 복원하지 않는다. 복원 후 다시 검증한다.
- 자동 완성은 SQL 키워드와 현재 소스에서 탐색한 테이블·열만 로컬에서 제안한다.
- 결과 표 정렬·열 필터·열 고정·범위 복사·셀 상세는 브라우저에서 수행한다. CSV는 현재
  필터와 표시 순서를 적용하며 분석과 비교는 원래 수신한 결과를 사용한다.
- 인증된 /api/studio/db/sources/{source_id}/favorites에 GET → Favorite[], POST
  {name,folder,sql} → Favorite, 하위 /{id}에 PUT {name,folder,sql} → Favorite,
  DELETE → 204. Favorite은 {id,name,folder,sql}이다. 명시적으로 저장한 SQL만 studio.json에
  소스별로 보관한다. 소스 삭제 시 함께 지운다. 에이전트에는 이 API와 이력을 제공하지 않는다.
- POST /drafts와 /export-drafts는 선택적 parameters를 받는다. SQL의 :name에 해당하는
  {name:{type:"text"|"number"|"date",value:string}} 형식이다. 서버에서 값 위치만 허용하고
  형식 검증 후 리터럴로 변환해 기존 SELECT 검증을 적용한다. 식별자나 SQL 조각을 받지 않는다.
  Draft의 input_sql은 입력 템플릿을 보존하고 sql은 실제 승인 대상이다. 값을 바꾸면
  초안을 무효화한다. Oracle 날짜 파라미터는 세션의 달력 설정에 영향을 받지 않도록 ANSI DATE
  리터럴로 렌더링한다. Oracle DUAL의 상수 투영에는 음수와 ISO 날짜 리터럴도 허용한다.
  실행·내보내기는 기존 일회용 초안 계약을 따른다.
- 결과 비교는 다른 탭의 결과를 기준으로 사용자가 선택한 키로 추가·삭제·변경을 구분한다.
  차트, 피벗, 통계와 비교는 현재 표시용 결과만 브라우저에서 처리하고 잘림 여부를 알린다.
