# §11.1–11.10 Excel 범위, 결과와 문서 변경

[아키텍처와 전체 계약 목록](architecture.md) · [공통 계획과 격리](architecture-data.md) · [사용 방법](excel-studio.md)

- [11.2 Excel 에이전트와 결과 전송](#112-excel-에이전트와-결과-전송) · [11.3 승인 환경의 모델 없는 사전 확인](#113-승인-환경의-모델-없는-사전-확인) · [11.4 변경 대상 확인](#114-변경-대상-확인)
- [11.5 결과 탭과 이전 표 참조](#115-결과-탭과-이전-표-참조) · [11.6 Excel 문서 변경과 되돌리기](#116-excel-문서-변경과-되돌리기) · [11.7 Excel 변경 권한과 Claude 격리](#117-excel-변경-권한과-claude-격리)
- [11.8 Excel 원본 열 주소와 헤더](#118-excel-원본-열-주소와-헤더) · [11.9 Excel 창의 선택 영역](#119-excel-창의-선택-영역) · [11.10 Excel 탐색기와 복수 시트 범위](#1110-excel-탐색기와-복수-시트-범위)

## 11.1 Excel Studio 계약

`services/excel_port.py`에 시트 접근 계약과 레이아웃을 두고 `excel_com.py`가 구현한다.
`excel_scope.py`는 선택 범위와 열 주소를 검증한다. `excel_preview.py`는 이 계약을 통해
단일·복수 시트를 읽고 미리보기를 만든다. 페이지 조회는 요청한 행만 캐시와 분리해 반환한다.
`excel_query.py`는 ExcelPlan 검증과 메모리의 행에 대한 조건 검사·열 선택·집계·정렬을 담당한다.
`services/excel.py`는 기존 ExcelPlan·Condition·HeaderRow 가져오기 경로를 유지하고,
STA 작업자에서 통합 문서와 적용 범위 확인, 결과 캐시, 변경 및 되돌리기를 관리한다.
조회 계산 모듈은 COM이나 ExcelService에 의존하지 않는다.

Windows 데스크톱 Excel 2016/2019/2021/2024(LTSC 포함) 및 Microsoft 365는 한 COM
어댑터를 쓴다. Windows에서 pywin32로 이미 실행 중인 Excel만 연결한다. 전용 STA 작업자
하나가 COM 객체를 소유하며 열린 통합 문서의 객체 동일성과 불투명 id를 매핑한다.
파일명·경로·활성 창으로 재결합하지 않는다. 닫히거나 교체되면 실패한다. 새로 열기·저장·
종료·매크로·임의 수식은 제공하지 않는다.

Excel 자동화와 Studio 데이터 반출은 기본 허용이다. Excel 탭에서 사용자가 **열린 문서 찾기**를
눌렀을 때 통합 문서 목록을 조회한다. 서버 시작 환경에 `SSD_STUDIO_EXCEL_AUTOMATION`,
`SSD_STUDIO_EXCEL_EXPORT`를 지정하면 해당 권한은 값이 정확히 `1`일 때만 허용한다.
두 권한 중 하나라도 차단되면 문서 목록을 포함한 Excel API와 Excel 에이전트 요청을 거절한다.
목록도 문서명을 가져오므로 자동화와 반출이 허용된 문서만 열린 환경에서 사용한다. DRM 적용 여부는
운영 환경에서 확인한다. 기본적으로 모델은 프롬프트 및 시트명·헤더·결과 건수 등
메타데이터만 받는다. §11.8의 결과 값 공유를 명시적으로 켜면 제한된 결과 행도 전달한다.
메타데이터와 셀 값 모두 해당 제공자로의 전달이 승인된 범위에서만 사용한다.

인증된 /api/studio/excel 아래 GET /books → [{id,name}], POST /insert
{book_id,result_id} → {inserted:true,undo:UndoInfo}. 모델에는 선택된 통합 문서 안의 시트·열 탐색,
조회·필터 적용/해제·차트 계획만 제공한다. 서비스는 §11.8에 따라 헤더와 원본 열 주소를
확인하고 조건(비교, 포함), 집계(count/sum/avg/min/max), 막대/선 유형을 검증·실행한다.
결과 {id,book_id,sheet,columns,rows,total,chart}에서 chart는 null 또는 "bar"/"line"이며
차트 데이터는 두 열(범주와 값)이다. 삽입은 사용자가 현재 미리보기 id로 요청한 경우에만
원래 통합 문서·시트에 수행한다. 결과 캐시는 메모리에서 개수를 제한한다.

내부 services/excel_com.py의 ExcelCom은 같은 작업자에서 동기적으로 books() → list[dict[str,str]]
(id,name), sheets(book_id) → list[str], read(book_id,sheet,*,header_row=None,selection=None,restricted=False,cancelled=None) → ExcelGrid,
filter(book_id,sheet,criteria: dict[int,str]) (1부터 시작하는 상대 열 번호에서 Excel 기준
문자열로의 매핑, 빈 매핑이면 해제), insert(book_id,sheet,kind,labels,values),
close()를 제공한다. 실제 버전과 DRM 환경은 별도 검증하고 개발 검증은 모의 COM만 사용한다.

headers(book_id,sheet,*,header_row=None,header_index=None,selection=None) → ExcelLayout은 열 탐색에 필요한 행만 읽는다.
COM은 큰 범위를 한 번에 최대 10만 셀씩 나눠 읽으며 전체 셀 수를 제한하지 않는다.
ExcelResults 컴포넌트는 result, onInsert, inserting, inserted, undone, disabled, loadPage를
받아 표·차트·Markdown 문서 보기와 명시적 삽입 버튼을 제공한다.

### 11.2 Excel 에이전트와 결과 전송

문서와 Workspace를 선택하면 오른쪽에 대화 입력창을 표시한다. 왼쪽 **Excel 탐색기**는 에이전트의 Provider 선택과 독립적으로 동작한다. Excel 전용 대화는
통합 문서에 연결되며 SSD의 터미널 및 Workspace 변경 도구와 분리된다.

`/excel-agent/{workspace_id}/{provider_id}/api`는 [§11.0 대화 격리](architecture-data.md#대화-격리)와 chat-ui를 쓴다.
실행 시작 시 client_context.excel_book_id를 고정한다. 모델에는 이 값을 인자로 받지 않는 읽기 전용
excel_plan 도구만 준다. action은 sheets, columns, query, filter, clear_filter, chart 및 §11.0의 Local review다.
대형 시트의 조회와 STA 대기를 고려해 ExcelTool.timeout은 호출당 300초다. 다른 도구와
전체 Run의 제한은 바꾸지 않는다. 취소 시 이미 실행 중인 COM 호출을 강제로 끊지 않는다.
다음 COM 블록을 읽기 전, 이전 결과나 임시 표의 압축 블록을 풀기 전과 결과 보관 전에
중단을 확인한다. TableRows.read의 선택 인자 cancelled로 같은 취소 이벤트를 전달한다.
지연·취소 로그에는 작업 종류와
경과 시간만 남긴다.
tool_call_completed.content의 JSON에 result_id와 요약만 넣는다. Studio는 인증된
GET /api/studio/excel/results/{result_id}로 해당 표를 가져온다. 데이터 표는 offset(0부터 시작,
기본 0), limit(선택, 1~500)을 받는다. ExcelResult의 total은 전체 결과 행 수, offset은
반환한 첫 행의 위치, page_size는 한 번에 가져올 수 있는 행 수다. 기본은 500행, 1만 셀,
텍스트 50만 자 범위에서 열 수와 가장 긴 행에 따라 조정한다. 차트와 메타데이터는
한 번에 전송하고 500행을 초과하는 열 목록은 화면에서 나눠 표시한다.
표는 기본 페이지 이동과 전체 연속 스크롤을 지원하며 보기 설정은 브라우저에
저장한다. 전체 보기에서도 필요한 구간만 전송한다. 표에서 드래그 또는 Shift+클릭으로
셀 범위를 선택하고 Ctrl+C 또는 버튼으로 복사한다. 전체 표 복사는 머리글과 모든 페이지를
포함한다. 탭 구분 텍스트에서 수식으로 해석될 수 있는 문자열을 보호한다.
query의 선택 인자 document_title은 결과의 같은 필드에 보존하고 문서 탭을 먼저 연다.
일반 조회도 문서로 전환할 수 있다. 클라이언트에서 결과와 조회 조건 설명(query_description)으로
Markdown 요약과 행별 상세 내역을 만들고 전체 문서를 복사할 수 있다. 셀 값은 서식과 구분한다.
복사 중에는 같은 결과 id·문서·오프셋·행 수를 확인하고 누락되거나 만료된 페이지가 있으면 중단한다.
Excel의 표·문서 탭에서 새로 복사하면 앞서 준비 중이던 복사를 취소한다. 이미 시작된
클립보드 쓰기가 있다면 완료를 기다린 뒤 최신 요청을 쓴다.
filter/clear_filter는
결과의 filter_action("filter" | "clear_filter" | null) 및 filter_description(string)으로
미리보기를 표시하고, 사용자가 POST /api/studio/excel/filter {book_id,result_id}로
확인하면 {applied:true,undo:UndoInfo}를 반환한다. 필터 적용 전 헤더를 다시 확인한다. 삽입·필터는
서버에 남은 해당 결과로만 한 번 실행한다.

### 11.3 승인 환경의 모델 없는 사전 확인

POST /api/studio/excel/inspect {book_id,sheet?,header_row?}는 시트를 생략하면 시트 목록, 지정하면
해당 시트의 열 목록을 ExcelResult로 반환한다. 이 경로는 모델을 호출하지 않는다.
두 정책은 목록과 동일하게 검사한다. DRM 환경에서 자동화와 헤더 반출 허용 여부를
모델 연동과 분리하여 확인하는 용도다.

### 11.4 변경 대상 확인

표시 중인 통합 문서·워크시트만 지원한다. 동일 이름 문서는 창 번호로 구분한다.
ExcelCom.sheet_identity(book_id,sheet)는 현재 시트의 IUnknown 참조를 반환한다. 필터·차트
미리보기는 이 참조를 STA에 보관하고, filter·insert의 keyword-only expected_sheet 인자로
전달한다. COM 어댑터는 변경할 객체의 동일성을 확인한다. 같은 이름으로 다시 만든 시트에는
변경을 적용하지 않는다.

### 11.5 결과 탭과 이전 표 참조

excel_plan의 sheets와 columns는 기본적으로 내부 탐색이다. 사용자가 시트 목록이나 열 이름·주소
매핑 자체를 요청할 때만 도구 입력에 show_metadata=true를 지정한다(기본 false).
도구는 두 작업의 요약에 show_metadata를 담는다. UI는 preview가 sheets 또는 columns이고
show_metadata가 true가 아니면 결과를 가져오지 않고 탐색 중 안내만 표시한다. 결과 탭과 이전 표
선택은 유지한다. 자동 승인 판단에는 내부 탐색도 포함한다. 탐색기의 열 목록은 대화 결과와 분리한다.

같은 Workspace·통합 문서·제공자의 대화에서 실행마다 최신 표시 결과를 별도 탭에 누적한다.
같은 run_id 안의 표시 결과는 해당 탭에서 최신 결과로 교체한다. 현재 탭의 표/차트/문서 보기,
적용 완료 여부를 독립적으로 유지하고 닫을 수 있다. 메모리에 최근 16개 탭까지 유지한다.
기본 입력은 적용한 통합 문서 범위다. 사용자가 선택한 표의 '이 표에서 이어서 조회'를 켜면
메시지 전송 시 client_context.excel_source_id에 그 결과 id를 고정한다. 탭을 바꾸면
참조를 해제한다. 모델은 id를 선택하거나 변경하지 못한다. 서버는 원래 통합 문서 id와
일치하는 캐시된 조회·필터·차트 결과의 전체 행과 결과 열을 새 입력으로 사용한다.
여러 페이지에 걸친 결과는 서버 메모리에 블록별로 압축한다. 페이지 조회와 후속 집계는
같은 결과를 사용하며 만료된 결과는 원본으로 대체하지 않는다.

ExcelResult.can_reference는 이전 표 입력 지원 여부다. 참조 중 sheets는 원래 시트명,
columns는 결과의 열 이름을 제공하며, query·chart는 이 표에만 적용된다.
참조 모드에서 필터 변경은 허용하지 않는다. 단일 원본 파생 차트는 그 시트에만 삽입한다. 복수 원본은 §11.10을 따른다. 서버는 표와 탐색용 메타데이터를 분리해 각각 최근 16개를 메모리에 둔다.
문서 변경을 실행한 결과도 읽기 전용으로 남긴다. Studio를 종료하면 모두 비운다.

### 11.6 Excel 문서 변경과 되돌리기

Excel 에이전트는 `prompts/excel.md`의 영문 시스템 프롬프트를 사용하고 사용자의 언어로 짧게 답한다. 모델은 excel_plan으로
조회와 미리보기만 요청한다. 저장·다른 이름으로 저장·문서 열기/닫기·실제 변경·되돌리기는
도구로 제공하지 않는다. Studio는 문서를 저장하거나 Excel의 저장 여부, 자동 저장, 경고
설정을 변경하지 않는다. 사용자가 Excel에서 직접 저장한다. 문서 변경과 되돌리기는 읽기
전용 또는 Excel AutoSaveOn이 켜져 있으면 거절한다. 해당 속성이 없는 구버전은 지원하되
판독 오류는 중단한다. 외부 이벤트 처리기나 DRM의 자체 저장은 통제할 수 없다.

기본 승인에서 모델이 필터 적용·해제나 차트 삽입을 제안하면 UI는 미리보기에서 해당 결과 하나에 대해
대상 문서·시트·동작과 저장 주의를 보여 주고 사용자 승인을 받는다. 대화에서의 허락이나
모델이 만든 인자로 승인할 수 없다. 모델이 접근할 수 없는
인증된 기존 /api/studio/excel/insert 및 /filter의 본문은 유지한다. 성공 시 기존 응답에
undo 필드를 더한다. 승인 창은 Studio UI가 제공하며 인증된 클라이언트의 변경 요청 자체를
승인으로 취급한다. GET /api/studio/excel/undo?book_id=... → {undo: UndoInfo | null},
POST /api/studio/excel/undo {book_id,undo_id} → {undo: UndoInfo | null}. UndoInfo는
{undo_id,book_id,sheet,action,result_id}이고 action은 filter, clear_filter, chart다.
통합 문서별 가장 최근 작업부터 역순으로 되돌린다. 서버의 STA 메모리에 전체 최대 16건을
결과 탭과 별도로 유지한다. 잘못된 문서·순서·중복 요청, 닫힘·시트 교체, 적용 뒤 충돌을
거부한다. 탭을 닫아도 선택한 통합 문서의 마지막 변경은 되돌릴 수 있다. 실행한 결과 id는
되돌린 뒤에도 재사용하지 않는다. 서버를 재시작하면 기록이 사라진다.

ExcelPort.filter와 insert는 변경 성공 시 STA 전용 복구 정보(object)를 반환한다.
ExcelPort.undo(book_id, sheet, change: object, *, expected_sheet: object) → None은
같은 통합 문서와 시트에서 적용 직후 상태를 대조해 자신이 삽입한 차트만 삭제하거나 이전
AutoFilter 범위와 조건을 복구한다. 안전하게 복원할 수 없는 필터는 변경 전에 거절한다.
Excel의 전역 Undo, 저장·재열기, 셀 덮어쓰기는 사용하지 않는다. 변경 도중 오류 시 가능한
범위에서 직전 상태 복원을 시도하고 실패하면 사용자가 Excel을 확인하도록 알린다.

### 11.7 Excel 변경 권한과 Claude 격리

Excel Studio의 Claude, Codex, Local LLM 대화에서만 **기본 승인**(초기값)과 **모두 허용**을
선택한다. OpenAI 호환은 기존 건별 승인을 유지한다. 선택은 UI 메모리에서 현재 Workspace,
제공자, 통합 문서, 대화 세션에 한정한다. 첫 메시지로 생성한 세션에는 선택이 이어진다.
새 대화, 세션 교체, 대상 변경, 화면 재로드 시 기본 승인으로 돌아간다. 변경 범위와
저장 제한을 알리고 실행 중 권한 선택을 잠근다. 모델의 권한 모드나 client_context로
허용할 수 없다. 이 선택은 Studio 인증을 거친 UI가 실행 완료 시 한 건을 승인하는 정책이다.

- 단일 읽기 전용 excel_plan은 변경을 직접 수행하지 않는다. ExcelPlan.insert_chart는
  기본 false이며 chart에서만 명시적으로 true일 수 있다. 원본 또는 이전 표를 Excel에
  삽입해 달라는 요청일 때만 true를 준다. 단순 차트는 계속 미리보기다. filter,
  clear_filter, 삽입 요청 차트의 도구 출력 JSON에만 change:true를 추가한다.
- UI는 전송 시 선택을 고정한다. 모두 허용이면 정상 종료한 실행의 최종 성공 계획이
  변경안일 때만 인증된 POST /api/studio/excel/auto-apply
  {book_id,result_id,session_id,run_id} → {undo:UndoInfo}로 승인한다. 오류·취소·중간 결과·
  단순 조회에는 자동 요청을 보내지 않는다. 원래 결과 탭에 적용 여부와 오류를 반영하고
  최근 변경 되돌리기를 갱신한다. 건별 승인 버튼 및 직접 되돌리기는 §11.6과 같다.
  Local의 review 시작과 같은 호출 ID로 정상 완료된 자식 검토는 앞선 변경안을 무효화하는
  탐색으로 본다. 자식 요약은 변경안으로 해석하지 않는다. 검토 실패·취소 시 자동 적용을 막는다.
- 서비스 내부 ExcelRun(session_id,run_id)은 허용된 제공자에서만 호스트의 ToolContext로
  만든다. ExcelService.plan(...,run=...)은 실행 출처를 메모리에만 보관한다.
  ExcelService.auto_apply(book_id,result_id,run)는 출처와 최종 계획, 변경 종류를 확인하여
  기존 apply와 같은 STA에서 대상·정책·1회 실행·저장 보호·되돌리기를 적용한다.
- Claude는 [공통 격리 정책](architecture-data.md#대화-격리)을 적용한 ClaudeCodeRuntime의 SDK 요청에 한해 허용한다.
  `mcp__host__excel_plan` 하나만 제공하고 Excel 프롬프트를 쓴다.

### 11.8 Excel 원본 열 주소와 헤더

- 열 주소는 원본 워크시트의 절대 열 A~XFD다. 대소문자를 구분하지 않고 서비스가
  검증·변환한다. 이름은 앞뒤 공백을 제거한 헤더를 그대로 비교한다. ID, OS, FW, SN,
  AA 등 주소 형태여도 이름 인자를 주소로 해석하지 않는다. 없는 이름, 중복 이름,
  잘못된 주소·역방향 범위·중복 선택·모호한 구조는 추측하지 않고 오류로 반환한다.
- excel_plan의 query와 비집계 chart는 range 문자열("A:Z", "B,D,F", "B:F,H")과
  columns 배열을 함께 받을 수 있다. 범위 뒤에 columns를 이어 붙인다. 배열 원소와
  group_by, measure는 이름 문자열 또는 {"address":"D"}다. conditions 항목은
  column(이름)과 address(단일 주소) 중 정확히 하나를 쓴다. 조건은 출력 밖의 열에도
  적용할 수 있다. query·chart는 기존 conditions의 AND에 any_of(조건 배열들의 OR)를
  AND로 결합한다. 각 배열 안은 AND이며 빈 그룹은 거절한다. 총 조건은 최대 12개다.
  Excel 필터 변경은 기존 열당 한 조건의 AND만 지원한다.
  범위는 실제 원본 열과 겹치는 부분만 선택한다. 이전 표는 원본 주소를
  유지하며 표시된 열만 사용한다. 집계값에는 원본 주소가 없고 이름으로 참조한다.
- header_row는 생략 시 자동, 양수는 실제 헤더 행 번호, 0은 헤더 없음이다. sheets,
  이전 표 참조에서는 지정하지 않는다. inspect 요청도 sheet와 함께 header_row를 받는다.
  자동 탐색은 사용 범위 첫 32행 안에서 빈 행을 건너뛰고 명확한 헤더를 찾는다.
  제목과 헤더를 구별하기 어려우면 행 번호를 요청한다. 헤더가 없으면 첫 데이터 행도
  보존하고 주소로만 조회한다. 헤더 없는 범위에 Excel 필터를 적용하지 않는다.
  빈 이름은 주소로만, 중복 이름은 주소로 구분한다. 중간 빈 열이 있어도 뒤 열은 밀리지
  않는다. 한 시트의 UsedRange는 XFD까지 지원한다. 원본 너비와 별개로 결과 표는
  최대 1,000열이다. 원본 필터 변경과 복원은 기존 1,000열 한도를 유지한다.
  columns로 전체 헤더를 탐색할 수 있으며 range로 주소 구간을 좁힐 수 있다.
- ExcelResult.header_row는 감지된 원본 행 번호(0은 헤더 없음, null은 시트 목록)다.
  조회 결과의 column_addresses는 출력 순서대로 원본 열 문자 또는 null을 담는다.
  columns 탐색 결과의 columns는 ["열 이름","주소"], 각 행은 [이름,주소 또는 null]이다.
  에이전트에는 names와 같은 순서의 addresses, header_row만 탐색 메타데이터로 추가한다.
  탐색에는 데이터 행을 보내지 않는다. 조회·차트·필터 미리보기의 도구 요약에는 전체 결과 행 수
  total, 출력 열 수 column_count, columns와 addresses, 문서 여부를 담는다. 열 정보가
  일부면 columns_truncated로 표시한다. 집계의 total은 집계 후 행 수다.
  **결과 값 모델 공유**는 기본 꺼짐이며 문서·제공자·대화 전환 시 초기화한다.
  실행 시 client_context.excel_share_values가 true일 때만 결과 첫 페이지에서 최대 20행,
  요약 내 열 이름·주소와 값 합계 JSON 약 12,000자 이내의 완전한 행을 rows로 보낸다.
  rows_truncated는 일부만 보낸 경우다. 이전 대화에 전달한 값은 회수되지 않는다.
  UI는 열 주소와 헤더 행을 표시한다. 결과의 **표**에서는 열 머리글
  오른쪽 경계를 드래그하거나 키보드로 각 열의 표시 너비를 조절한다. 원본 문서는 변경하지 않는다.
- services/excel_port.py의 ExcelLayout(top:int,left:int,bottom:int,header_row:int,
  headers:tuple[str,...],selection:str|None=None)은 고정된 원본 범위와 헤더다.
  top,left,bottom은 UsedRange 또는 §11.9에서 지정한 선택 영역의
  실제 시작 행·시작 열·마지막 행이며 너비는 len(headers)다. ExcelGrid(layout:ExcelLayout,
  rows:Iterable[list[object]],read_columns?)의 rows는 헤더 아래 데이터이며 STA 작업자에서만 순회한다.
  큰 범위나 넓은 시트에서 필요한 열이 확정되면 read_columns(indices, skip_empty)로 오름차순의 0부터
  시작하는 상대 열 번호를 전달하고 연속된 구간별로 읽어 같은 행끼리 결합한다.
  선택 열이 모두 비면 원본 행이 비었는지 확인해 기존 행 구성을 유지한다. 빈 값이 조건에
  맞을 수 없으면 skip_empty로 이 확인을 생략한다. ExcelPort.headers와
  read는 keyword-only header_row:int|None=None과 selection:str|None=None을 받아 각각 ExcelLayout과 ExcelGrid를
  반환한다. read에는 실행 취소를 알리는 cancelled:threading.Event|None도 전달한다.
  headers는 필요한 행만 읽는다. 쓰기 전 서비스에서 원본 범위와 헤더를 재확인한다.
  filter와 insert는 keyword-only expected_layout:ExcelLayout과 expected_sheet를 받아
  COM에서 대상 구조를 다시 확인한다. 필터 범위는 감지한 헤더 행부터 bottom까지이며
  필터 필드 번호는 left부터 1로 센다. 이전 표에서 만든 차트도 첫 원본 구조를 기준으로 한다.

모델은 임의의 데이터 행을 헤더로 지정할 수 없다. 사용자가 Excel 탐색기에서 고정한
헤더·열을 §11.10의 범위로 적용한다. 기존 단일 원본의 excel_header_id 및 선택적
excel_column_scope 조합은 호환용으로만 유지한다. 원본 헤더와 시트 동일성을 검증한다.
모델의 열 탐색·조회·조건·집계·차트·필터 조건은 그 주소에 한정한다. 출력 열을 생략하면
선택한 열을 원본 순서로 쓴다. 제한된 입력은 선택한 셀만으로 빈 행을 판단하고 헤더 없는
시트에서도 지정한 열을 유지한다. 원본 필터 변경은 시트의 필터 전체에 적용된다.
이미 전달한 대화 기록에는 소급하지 않는다.

### 11.9 Excel 창의 선택 영역

**Excel 탐색기**에서 사용자가 요청할 때만 인증된 POST /api/studio/excel/selection
{book_id,header_index?}로 현재 선택 영역의 열을 확인한다. 모델 호출 없이 ExcelService.selection과
STA의 ExcelPort.selection(book_id,header_index) → (시트명, 시트 동일성, ExcelLayout)을 사용한다.
통합 문서에 속한 보이는 창의 Selection을 읽는다. 창이 여러 개면 해당 문서의 활성 창이
명확해야 한다. 보이는 워크시트의 연속된 셀 영역 하나만 허용한다. header_index는 영역 안의
1부터 시작하는 상대 행(기본 1)이며 0은 헤더 없음이다. 헤더까지의 행을 제외하고 0이면
첫 행부터 포함한다. 영역 밖 행은 거절한다. ExcelResult.header_row는 기존처럼 실제 행 번호다.

선택한 주소는 ExcelLayout.selection과 ExcelResult.selection에 워크시트 내 A1 표기로 담는다.
사용자가 적용하면 §11.10의 시트별 헤더와 열 제한에 포함한다.
모델에 selection을 탐색 메타데이터로 알리며 모델·클라이언트로부터 주소를 받지 않는다.
선택이 바뀌어도 고정한 좌표의 최신 값만 읽고 빈 가장자리 열도 유지한다. 시트 동일성과
헤더를 재검증하며 실패하면 시트 전체로 전환하지 않는다. 이전 표와 차트도 원본 주소를
유지한다. 원본 필터는 헤더와 데이터 행이 있고 기존 필터가 없거나 동일 범위일 때만 변경한다.

### 11.10 Excel 탐색기와 복수 시트 범위

- DB와 Excel은 왼쪽 StudioDock(접기, 드래그·방향키 너비 조절, 좁은 화면 위아래 배치)을 공유한다.
  문서를 펼치면 보이는 시트 전체를 /inspect로 받고 시트를 펼치거나 범위를 적용할 때만 헤더를 읽는다.
  검색은 열린 문서 및 불러온 시트·열 이름과 원본 열 주소에 적용한다. 접거나 비활성화하면
  예약 검색과 탐색 요청을 중단한다. 탐색과 체크는 현재 문서·대화·결과·권한을 변경하지 않는다.
- 초안은 한 문서 안의 시트별 사용 범위 또는 고정 Selection 하나, 헤더, 전체 또는 일부 열이다.
  문서 체크는 현재 보이는 시트 전체다. 다른 문서에서 체크하면 초안만 교체한다.
  적용하기 전에는 이전 범위를 사용하며 빈 초안을 적용하면 에이전트 대상을 해제한다.
  실행·승인·변경·되돌리기와 적용을 겹치지 않는다. 대상 변경 시 이전 표 참조와 결과·권한을
  초기화한다. 같은 범위에서 이전 표 참조만 해제하면 기존 결과를 유지한다. Provider·대화 전환은 적용 범위를 넓히지 않는다.
  확인하지 않은 헤더 편집은 시트별로 유지하고 선택한 시트의 미확인 편집이 있으면 적용을 막는다.
  새로 고침으로 같은 문서 id의 표시명이 바뀌면 대화·표 참조를 유지하고 승인 창에도 새 이름을 쓴다.
- POST /api/studio/excel/inspect에 selection_id(가져온 헤더 id)와 header_index를 함께 주면
  같은 시트의 고정 주소에서 상대 헤더만 다시 읽는다. 사용 범위는 기존 실제 header_row 또는
  첫 행·N번째 행을 위한 header_index를 쓴다. ExcelPort.headers의 선택 인자 header_index는
  영역 기준 1부터 시작하고 0은 헤더 없음이다. 기존 header_row와 함께 지정할 수 없다.
- 인증된 POST /api/studio/excel/scopes {book_id,sheets:[{sheet,catalog_id,header_id,columns}]} →
  {scope_id,book_id}. 중복 없는 한 개 이상의 시트에 대해 탐색한 원본 헤더 id와
  columns(null은 전체, 배열은 중복 없는 1~16,384개 원본 주소)를 검증한다. header_id가
  명시적으로 null이면 아직 탐색하지 않은 사용 범위 전체 열의 자동 헤더를 적용 시 확정한다.
  탐색기는 체크 당시 /inspect 시트 목록의 결과 id를 항목별 catalog_id로 보관한다.
  서버는 최근 128개 목록의 문서와 시트별 동일성을 STA에서 별도로 고정한다. 다른 창의
  목록 조회와 새로 고침은 기존 체크의 동일성을 바꾸지 않는다. 원본 헤더 id로 이미 동일성을
  고정한 직접 API 요청만 catalog_id를 생략할 수 있다. 둘 다 주면 둘 다 일치해야 한다.
  빈 배열, 만료, 변경, 문서 불일치는 거절한다. STA에서 시트 동일성, 헤더와 주소, 열 제한을
  함께 고정한다. 시트 사이에 다른 STA 작업을 허용하고 연결이 끊어지면 다음 시트 처리를 중단한다.
  탐색용 헤더와 적용된 범위는 표·메타데이터 결과 캐시와 독립적으로 보관한다.
  탐색한 원본 헤더의 고정 정보는 최근 4,096건이다. 이미 적용한 범위는 별도 참조로 유지한다.
  COM 객체는 STA를 벗어나지 않는다. 적용 범위는 최근 32개이며 재시작하면 사라진다.
- 실행 컨텍스트는 excel_book_id와 excel_scope_id로 범위를 지정한다. 범위 없는 문서 id만으로는
  에이전트 접근을 거부한다. 모델은 id를 지정하지 않는다. excel_source_id는 같은 적용 범위의
  이전 표만 허용한다. sheets는 허용된 이름만 반환하며 offset으로 긴 목록을 이어서 탐색한다.
  offset은 모델 요약에만 적용하며 표시용 목록은 완전하게 유지한다.
  시트별 columns와 단일 시트 동작은 고정한 헤더·주소·열만 허용한다. 일부 열만 적용한
  원본 시트의 ExcelResult와 도구 요약에 restricted_columns로 허용 열 수를 알린다.
  ExcelCom은 열 제한이 있으면 read(restricted=True)로 작은 범위도 데이터 행을
  read_columns로만 읽는다. 전체 헤더 판독과 구조 대조는 유지한다.
  시트 목록 탐색 시 보이는 시트의 동일성도 STA에 보관한다. 같은 이름의 시트를 교체했다면
  다시 목록을 확인해야 하며 이전에 적용한 범위는 여전히 원래 동일성만 허용한다.
  적용 목록과 이전 표를 검증하는 ExcelPort.sheet_identities(book_id, names, cancelled)는
  해당 통합 문서를 한 번 찾아 지정한 시트만 순서대로 대조할 수 있도록 동일성 목록을 반환한다.
  STA에서 시트 사이에 취소를 확인하고 동일성 객체를 외부로 반환하지 않는다.
- excel_plan의 query·chart는 sheet 대신 서로 다른 시트 이름 배열 sheets(2개 이상)를 받을 수 있다.
  원본에서만 허용하며 공통의 정확한 이름으로 조건·투영·집계를 시트별로 수행한다.
  명시한 이름 또는 생략 시 동일 순서의 전체 헤더가 유일하고 비어 있지 않아야 한다.
  조건(OR 포함)·출력·그룹·측정에 쓰는 공통 열은 필터보다 먼저 원본 값의 형식을 확인한다.
  빈 셀은 건너뛰며 정수와 실수는 같은 숫자 형식이다. 텍스트·숫자·논리값이 섞이거나
  조건의 비교값이 열과 다른 형식이면 변환하지 않고 거절한다.
  집계는 시트별로 계산하고 첫 열에 원본 시트를 붙인다.
  비교 차트는 group_by 없이 시트당 집계값 하나를 쓴다. 통합 결과는 sheet가 '통합 결과'인
  가상 표로 페이지·문서·후속 조회를 지원한다. 공통 주소가 없으면 null이다.
  공유를 끄면 집계값도 모델에 보내지 않는다.
- 복수 원본 차트와 그 파생 차트는 원본 중 대상 한 곳을 target_sheet로 지정한 경우에만
  삽입할 수 있다. ExcelResult.source_sheets와 target_sheet로 원본과 변경 대상을 구분하고
  승인 시 대상 시트를 표시한다. 변경 직전 원본 동일성과 레이아웃을 다시 검사한다.
  필터는 단일 원본 시트만 허용한다. 일괄 변경·여러 문서 결합은 제공하지 않는다.
