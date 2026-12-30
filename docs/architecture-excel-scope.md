# §11.8–11.10 Excel 탐색기와 원본 범위

[전체 계약](architecture.md) · [Excel 연결과 결과](architecture-excel.md) · [공통 조회 조건](architecture-data.md#모델과-계획-검증) · [사용 방법](excel-studio.md)

- [11.8 Excel 원본 열 주소와 헤더](#118-excel-원본-열-주소와-헤더) · [11.9 Excel 창의 선택 영역](#119-excel-창의-선택-영역) · [11.10 Excel 탐색기와 복수 시트 범위](#1110-excel-탐색기와-복수-시트-범위)

### 11.8 Excel 원본 열 주소와 헤더

- 열 주소는 원본 워크시트의 절대 열 A~XFD다. 대소문자를 구분하지 않고 서비스가
  검증·변환한다. 이름은 앞뒤 공백을 제거한 헤더를 그대로 비교한다. ID, OS, FW, SN,
  AA 등 주소 형태여도 이름 인자를 주소로 해석하지 않는다. 없는 이름, 중복 이름,
  잘못된 주소·역방향 범위·중복 선택·모호한 구조는 추측하지 않고 오류로 반환한다.
- excel_plan의 query와 비집계 chart는 range 문자열("A:Z", "B,D,F", "B:F,H")과
  columns 배열을 함께 받을 수 있다. 범위 뒤에 columns를 이어 붙인다. 배열 원소와
  group_by, measure는 이름 문자열 또는 {"address":"D"}다. conditions 항목은
  column(이름)과 address(단일 주소) 중 정확히 하나를 쓴다. 조건은 출력 밖의 열에도
  적용할 수 있다. query·chart는 [공통 조회 조건](architecture-data.md#모델과-계획-검증)을 따른다.
  빈 그룹은 거절하며 Excel 필터 변경은 열당 한 조건의 AND만 지원한다.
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

- [공통 탐색기](architecture-data.md#화면의-대화-대상과-초안)에서 문서를 펼치면 보이는 시트 전체를 /inspect로 받고 시트를 펼치거나 범위를 적용할 때만 헤더를 읽는다.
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
