# §12.5·12.7–12.8 DB 탐색기와 메타데이터

[전체 계약](architecture.md) · [DB 소스와 조회](architecture-db.md) · [에이전트 도구](architecture-db.md#122-격리된-db-에이전트) · [사용 방법](db-studio.md)

- [Oracle 조회 범위](#125-oracle-식별자와-결과-수명) · [테이블 검색과 미리보기](#127-테이블-검색과-50행-미리보기) · [열 검색, 키와 인덱스](#128-설명-열-검색과-키인덱스)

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

### 12.7 테이블 검색과 50행 미리보기

[공통 탐색기](architecture-data.md#화면의-대화-대상과-초안)나 검색 탭을 숨기면 예약된 검색과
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
검색은 [§12.2의 에이전트](architecture-db.md#122-격리된-db-에이전트)도 사용한다. 미리보기는 인증된 REST로만 제공한다.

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
