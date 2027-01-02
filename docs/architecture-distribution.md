# §10 Windows 실행 파일, 업데이트와 폴더 선택

[아키텍처와 전체 계약 목록](architecture.md)

## 10. 배포: Windows 실행 파일

`packaging/build_exe.py`가 PyInstaller(`packaging/ssd-studio.spec`, `build` 의존성 그룹)로 onedir 번들 `dist/SSDStudio/`(`ssd-studio.exe`, `ssd-studio-console.exe`, `_internal/`, `BUILD-INFO.txt`)과 zip(`SSDStudio-<버전>-<커밋>-win-x64.zip`)을 만든다. 두 실행 파일은 같은 `_internal/`과 SSD Studio 아이콘을 사용한다.

- 수동 설치용 `SSDStudio-<버전>-win-x64.zip`은 버전별 `SSDStudio-<버전>/` 아래에 동일한 파일을 담는다. 구버전과 같은 위치에 압축을 풀어도 실행 파일과 화면 리소스가 섞이지 않는다. 기존 자동 업데이트는 커밋 해시를 포함한 ZIP과 고정 경로 `SSDStudio/ssd-studio.exe`를 계속 사용한다. `--no-zip`은 두 ZIP을 모두 생략한다.
- Windows 창 제목에 실행 중인 앱 버전을 표시하고 시작 로그에 버전과 실행 파일 경로를 남긴다. Windows 탐색기의 실행 파일 속성에도 제품 버전과 파일 버전을 넣는다. 배포본은 포함된 프런트엔드를 사용한다. 소스 실행용 `SSD_STUDIO_FRONTEND_DIST` 환경 변수는 배포본에서 무시한다.

| 항목 | 계약 |
|---|---|
| 진입점 | `packaging/launcher.py` → `ssd_studio.frozen.run()` → `ssd_studio.__main__.main()`. Windows x64 배포본은 기본으로 pywebview 내장 창을 연다. Windows 소스 실행은 `--desktop`으로 내장 창을 연다. `--browser`는 기본 브라우저, `--no-browser`는 서버만 실행한다. `--dev`는 기존 Vite 경로를 사용한다. |
| 웹 엔진 | Windows 10/11 x64, .NET Framework 4.6.2 이상, Microsoft Edge WebView2 Evergreen Runtime이 필요하다. ZIP에는 pywebview와 WebView2 SDK DLL/로더가 들어간다. 런타임은 OS에서 제공하거나 사용자가 설치한다. [pywebview 엔진](https://pywebview.flowrl.com/guide/web_engine.html) · [Microsoft 배포 안내](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution) |
| 프론트엔드 | spec이 `frontend/dist`를 번들의 `frontend/dist`에 넣는다. `_frontend_dist()`는 `sys.frozen`이면 `sys._MEIPASS/frontend/dist`를 쓴다(소스 실행에서만 `SSD_STUDIO_FRONTEND_DIST`가 우선) |
| 프롬프트 | `ssd_studio/agent/prompts/*.md`를 데이터 파일로 넣는다(`importlib.resources`로 읽는다) |
| ConPTY | pywinpty의 DLL과 실행 중에 띄우는 `OpenConsole.exe`·`winpty-agent.exe`를 `winpty/`에 넣는다 |
| Claude·Codex | Python SDK만 패키징한다. 배포본에 `claude.exe`나 `codex.exe`가 들어가면 빌드가 실패한다. 실행 PC에 설치된 CLI와 로그인은 6장의 규칙을 따른다. |
| `fs_grep` | 묶인 앱에는 인터프리터가 없다. `run()`이 agent-loom `enable_frozen_search()`에 `ssd-studio-console.exe`와 `SEARCH_PROCESS_ARG`를 전달한다. agent-loom은 창 없이 파이프로 이 프로세스와 통신한다. 검색 프로세스는 서버 모듈을 import하지 않고 `run_search_process()`를 실행한다. |
| 자식 프로세스 격리 | 부트로더가 남기는 상속 상태를 서버 모듈 import 직후, 서버 시작 전에 되돌린다. `SetDllDirectoryW(_internal)`은 `os.add_dll_directory(_internal)`(이 프로세스에만 적용, 핸들 유지)로 바꾼 뒤 `SetDllDirectoryW(None)`으로 지우고, PATH에서 `_internal` 하위 항목(`pywin32_system32`)을 빼고, `PYINSTALLER_RESET_ENVIRONMENT=1`을 둔다. 이 프로세스가 나중에 import하는 확장 모듈은 `_internal`의 DLL(vcruntime140_1.dll, python3.dll 등)을 계속 찾고, 터미널·git·Claude CLI는 번들 DLL을 먼저 읽지 않는다 |
| 콘솔과 로그 | `ssd-studio.exe`는 Windows GUI 실행 파일이며 기본 실행은 콘솔을 만들지 않는다. 브라우저·서버 전용 모드, 개발 모드와 명령줄 출력에는 `ssd-studio-console.exe`를 사용한다. 탐색기가 만든 전용 콘솔에서만 창 제목을 바꾸고 QuickEdit을 끈다. 내장 창 모드의 로그는 데이터 디렉터리의 `logs/studio.log`에 남긴다. 해당 위치에 쓸 수 없으면 사용자 임시 디렉터리를 사용한다. |
| 시작과 대체 경로 | 서버가 lifespan 시작과 루프백 소켓 등록을 완료한 뒤에 창을 연다. 포트 바인딩이나 서버 시작 실패는 원인과 로그 위치를 네이티브 대화 상자에 표시한다. 일반 실행에서 WebView2 엔진 초기화는 최대 45초, Studio 화면 탐색은 초기화 완료 후 최대 20초를 기다린다. 자동 업데이트의 시험 실행에서는 기존 업데이트 실행기와의 호환을 위해 두 단계에 합계 20초를 사용한다. 일반 실행에서 WebView2가 없거나 두 단계 중 하나가 실패하면 해당 사유와 로그 위치를 표시하고, 사용자가 선택하면 이미 준비된 서버를 기본 브라우저로 연다. GUI 실행에서는 종료 대화 상자를 닫아 서버를 종료한다. 콘솔 실행에서는 Ctrl+C로 종료한다. 자동 업데이트의 시험 실행에서 실패하면 사유를 기록하고 업데이트 실행기가 이전 버전 복구를 시도한다. |
| 내장 창 종료 | 웹 화면을 시작한 뒤 창을 닫을 때는 터미널과 실행 작업 종료를 안내하고 확인받는다. 엔진 초기화 중에도 종료를 요청할 수 있다. 창은 종료 상태를 표시하고, 서버가 lifespan에서 Agent Hub, 터미널 및 Studio가 소유한 자식 프로세스를 정리하고 끝나면 닫힌다. Windows 콘솔 서버는 시작할 때 상속된 Ctrl+C 무시 설정을 해제하고 Ctrl+C를 정상 종료 요청으로 처리한다. 모든 모드에서 진행 중인 요청은 최대 5초간 기다린 뒤 남은 요청을 취소하고 lifespan 정리를 진행한다. |

Windows Studio 서버의 Proactor 이벤트 루프는 파이프로 출력을 받는 `claude.exe` 자식 프로세스를 콘솔 창 없이 시작한다. CLI 버전 및 계정 조회와 SDK 모델 목록 조회에 같은 규칙을 적용한다. 동기 방식인 Codex Python SDK의 `codex app-server`와 스키마 조회에도 `CREATE_NO_WINDOW`를 적용한다. 서버가 실행되는 동안 해당 SDK 모듈에서만 프로세스 생성 옵션을 변경한다. 사용자가 터미널에서 실행하는 명령은 ConPTY를 사용한다.

프런트엔드 프로덕션 빌드는 React 런타임과 xterm을 각각 별도 청크로 생성한다. 진입 HTML은 두 청크를 모두 미리 불러온다. Vite는 압축 전 최소화된 JavaScript 청크가 900 kB를 넘으면 경고한다.

빌드 확인에는 콘솔 실행 파일의 `--version`, WebView2 번들 파일과 Windows SSH 인증 초기화에 필요한 `win32timezone` 모듈 검사가 포함된다. 배포 검증에서는 ZIP을 풀어 내장 창 시작, 터미널 열기, 창 닫기, 같은 포트 재실행과 브라우저 대체를 확인한다. 저장한 직접 연결 SSH 호스트에 비밀번호로 한 번 로그인한 뒤 같은 연결에서 허용 디스크와 VM을 조회한다. 서명, 설치 프로그램, Linux 번들은 없다.

#### Windows 내장 창의 화면 복구

- pywebview 6.2.1의 WinForms 초기화와 번들 SDK(1.0.3856.49)를 쓰되, 기본 EdgeChrome은 생성 즉시 공유 가능 환경을 열므로 Studio STA에서 직접 환경과 컨트롤러를 만든다. 기존 프로필을 `ExclusiveUserDataFolderAccess=true`로 열며 공유로 재시도하지 않는다. 호스트 객체·개발자 도구·브라우저 단축키 차단과 origin 제한은 그대로다.
- 활성 창의 Ctrl+Shift+R은 컨트롤러 AcceleratorKeyPressed와 폼에서 소비한다. 키 반복은 무시하고 이벤트 반환 후 처리한다. 설정 → 정보는 내장 창의 User-Agent 표식 `SSDStudioDesktop`이 있을 때만 같은 origin의 `/_studio/display-recovery` 새 창 요청을 제공한다. 네이티브는 사용자 동작인 Studio 요청만 받아 복구 버튼, 이 창의 자동 복구 스위치와 최근 결과를 표시한다. 서버 API나 JS 브리지는 추가하지 않는다.
- 수동 요청은 재출력 후에도 실제 표시를 판정할 수 없어 GPU 교체를 시도한다. 독점 환경의 프로필, BrowserProcessId와 GetProcessInfos의 유일한 Browser/Gpu, 현재 호스트 → 브라우저 → GPU의 부모·생성 시각과 실행 경로를 대조한다. 열린 핸들을 유지하고 종료 직전에 재검증한다. 불명확하거나 이미 교체 중이면 종료하지 않는다. WebView2가 GPU를 재생성하는 동안 페이지, 실행과 연결을 직접 조작하지 않는다.
- ProcessFailed의 RenderProcessUnresponsive는 활성·표시 상태에서 5초 간격 세 번 연속 비동기 응답 실패 시에만 재출력을 시도한다. 비활성·잠금·최소화·대화상자·탐색·긴 타이머 공백에는 감지를 초기화한다. 자동 시도는 한 번에 하나, 60초 간격, 10분에 최대 두 번이다. GpuProcessExited는 자체 재생성을 기다린다. 자동으로 프로세스를 종료하지 않는다. RenderProcessExited에는 사용자 선택으로 Reload, BrowserProcessExited에는 선택 후 새 일회용 인증 주소로 컨트롤러 재생성이 필요하다.
- ExecuteScriptAsync는 렌더러 응답, requestAnimationFrame은 프레임 콜백 진행만 확인한다. GPU 교체 뒤에는 PID 변경과 새 프레임을 따로 확인한다. 둘 다 모니터까지의 합성을 증명하지 못한다. CapturePreview도 데스크톱의 실제 출력 확인 수단이 아니며 정적 화면 비교·상시 캡처는 하지 않는다. 자동 성공은 확인된 응답 범위만 표시한다. 실패 시 네이티브 창에서 재시도·화면 새로고침·취소를 선택한다. 새로고침은 초안과 미저장 편집을 잃을 수 있고, 현재 AgentChat은 Codex만 재연결을 요청한다(마지막 구독 해제 뒤 30초 유예, agent-loom 18장). 다른 Run은 연결 해제로 취소될 수 있다.
- 서버 종료 요청(업데이트 포함)부터 복구를 중지한다. studio.log에는 장애와 복구 시점의 버전·상태·소요 시간·프로세스 종류와 PID·메모리 통계만 남기며 URL, 명령줄, 페이지 내용이나 예외 본문을 기록하지 않는다.
- Microsoft [프로세스 모델](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/process-model) · [장애 이벤트](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/process-related-events) · [환경 독점](https://learn.microsoft.com/en-us/microsoft-edge/webview2/reference/win32/icorewebview2environmentoptions2)

#### 파일 드롭

- 파일 트리에서 에이전트 탭으로 끌면 대화를 표시한다. 탭이나 에이전트 패널에 놓으면 원본 파일과 대화의 Workspace가 일치할 때만 상대 경로를 현재 입력란의 초안에 추가한다. 자동 전송이나 파일 내용 업로드는 하지 않는다.
- 내장 창에서 탐색기 파일을 한 번에 최대 100개 놓으면 WebView2의 `postMessageWithAdditionalObjects`로 `studio-file-drop:<UUID>`와 File 객체를 전달한다. 요청과 현재 문서가 모두 Studio origin일 때만 네이티브가 WebView2 파일 객체의 경로를 읽어 `{id, paths}`로 돌려준다. 문자열로 지정한 파일을 조회하지 않는다. 응답 시점에 원래 대화의 입력란이 활성 상태일 때만 삽입한다.
- 일반 브라우저에서 외부 파일의 전체 경로를 확인할 수 없으면 경로 복사 방법을 안내한다.

### 10.1 업데이트

- Windows ZIP 내장 창은 버전·경로와 무관하게 프로세스와 창에 같은 AppUserModelID(`GanghyunLee.SSDStudio`)를 사용한다. 창을 표시하기 전에 작업 표시줄 재실행 대상으로 현재 GUI 실행 파일과 런처가 정규화한 인수만 지정한다. 창 제목에는 버전을 유지한다. 기존 고정 항목을 직접 편집하지 않는다.
- 최초 실행 경로 외에도 같은 데이터 디렉터리의 검증 기록에 등록된 중간 버전에서 시작하면 더 새로운 활성 버전을 검증한 뒤 실행한다. 별도로 압축을 푼 복사본과 새 버전 시험 실행에는 이 규칙을 적용하지 않는다.

- 화면을 열면 인증된 `GET /api/studio/updates`로 `GanghyunLee/ssd-studio`의 GitHub 최신 정식 Release를 확인한다. 더 높은 버전이면 상단에 알리고 설정 → 정보에서 다시 확인할 수 있다. 버전은 정수 세 부분을 비교하고 초기 배포 태그 `v0.01`은 `0.0.1`로 취급한다. 조회 실패는 정보 화면에 표시한다.
- 공개 조회는 먼저 같은 네트워크 설정으로 GitHub 웹의 `releases/latest` 리다이렉트를 읽는다. 해당 저장소의 HTTPS 태그 경로와 버전을 검증한다. 설치 버전이 최신이면 웹 조회로 끝내고, 더 새 버전이 있거나 웹 조회가 실패하면 API에서 릴리스 정보와 ZIP 메타데이터를 읽는다. 웹에서 새 버전을 확인했는데 API 요청이 실패하거나 Windows ZIP 정보가 없으면 같은 태그의 GitHub 공개 배포 파일 목록(`expanded_assets`)을 확인한다. 조회와 준비 모두 같은 절차를 사용한다. 정해진 저장소·태그 경로의 파일명과 같은 항목의 SHA-256을 확인해야 공개 다운로드를 허용한다. 공개 태그가 API 결과와 일치하고 API가 SHA-256을 제공하면 다운로드는 GitHub 공개 URL을 사용해 추가 API 요청을 줄인다. 공개 요청에는 토큰을 보내지 않는다. 토큰을 설정한 비공개 경로는 API를 사용한다.
- API 조회가 사용량 제한을 받으면 `Retry-After` 또는 한도 초기화 시간까지 같은 Studio 프로세스에서 API 조회를 멈춘다. 둘 다 없으면 1분 후 다시 시도할 수 있다. 웹에서도 버전을 확인할 수 없으면 `update_rate_limited`를 표시한다. 그 외 HTTP 403은 `update_release_forbidden`이다. 조회 실패 시 정보 화면에 GitHub 릴리스 페이지 링크를 표시한다.
- 응답은 `{current_version, update}`다. `update`는 새 버전이 없으면 null, 있으면 `{version, release_url, asset_name, can_prepare, notice?}`다. 공개 목록을 사용한 경우 `notice`로 API 실패 사유와 대체 조회 결과를 표시하고, 요청 한도가 걸리면 서버 현지 시각으로 API 재시도 가능 시간을 알린다. 두 경로 모두 파일 정보를 얻지 못하면 수동 다운로드 링크를 유지한다. `asset_name`에는 Windows x64 ZIP 이름 또는 null이 들어간다. `win-x64.zip`과 이 장의 빌드 스크립트가 만드는 이름을 인식한다.
- Windows의 인증된 `POST /api/studio/updates/prepare`는 `{version}`을 받아 현재 Release를 다시 확인한 뒤 해당 ZIP을 준비한다. API로 찾은 파일은 메타데이터의 크기와 제공된 SHA-256을 검증한다. 공개 목록으로 찾은 파일은 정확한 바이트 수가 없어 다운로드 크기를 1 GiB로 제한하고 SHA-256 일치를 필수로 한다. 공개 목록에서는 자산 ID 대신 SHA-256에서 유도한 별도의 숫자 키를 쓴다. 두 경로 모두 예상 배포 구조와 안전한 경로를 검사한 후 데이터 디렉터리의 `updates/<버전>-<릴리스 자산 ID>/SSDStudio/`에 완성된 폴더와 검증 기록을 함께 게시한다. 응답은 수동 실행에 사용할 `{executable}`이다. 검증 기록이 없는 기존 폴더를 재사용할 때는 릴리스 ZIP으로 내용을 다시 확인한다.
- 인증된 `GET /api/studio/updates/local`은 GitHub 연결 없이 준비된 상위 버전과 자동 재시작 지원 여부, 마지막 재시작 실패 원인과 로그 경로를 돌려준다. **설정 → 정보 → 업데이트**에서 준비된 버전에 **업데이트 후 재시작**을 제공한다. 자동 재시작을 사용할 수 없거나 실패하면 표시된 경로에서 같은 데이터 디렉터리로 수동 실행할 수 있다.
- 인증된 `POST /api/studio/updates/apply`는 `{version, confirm_stop}`만 받는다. 서버가 데이터 디렉터리의 검증 기록으로 준비된 상위 릴리스를 고른다. 인계 직전까지 실행 중인 터미널과 에이전트 Run(재연결 대기 중인 Run 포함)을 확인하고, 종료에 동의하지 않았으면 `409 update_work_active`를 돌려준다. 인계 중 요청은 중복 실행되지 않는다. Windows ZIP 런처로 실행한 Studio에서 지원한다.
- 별도 런처 프로세스가 데이터 디렉터리의 시작 잠금을 잡고 기존 Studio를 기다린다. 요청 응답 뒤 기존 서버가 정상 종료 경로로 들어간다. Agent Hub, 터미널과 서비스 정리가 성공하고 기존 프로세스가 끝난 뒤에만 새 버전을 시작한다. 런처는 정규화된 절대 `--data-dir`, 포트 지정과 창 모드를 전달한다. 새 Studio가 자체 세션을 발급하며 인계 인수와 로그에 세션 토큰이나 자격 증명을 넣지 않는다.
- 새 프로세스가 서버 시작을 완료하고, 내장 창 모드라면 WebView2 탐색도 성공하면 해당 릴리스를 데이터 디렉터리의 활성 버전으로 원자적으로 기록한다. 기존 실행 파일을 같은 데이터 디렉터리로 열면 기록된 활성 버전이 해당 실행 파일보다 새로울 때 연결한다. 같은 경로의 실행 파일을 수동으로 교체해 활성 기록과 버전이 같거나 더 새로워지면 그 실행 파일에서 서버를 시작한다. 이전 버전 파일도 보관한다.
- 기존 Studio의 종료 실패나 시간 초과 시 새 버전을 시작하지 않는다. 새 버전의 실행 오류나 준비 시간 초과 시 활성 버전 기록을 유지하고 이전 exe를 같은 옵션으로 시작한다. 원인과 로그 경로는 Windows 대화 상자와 다음 Studio 정보 화면에 표시한다.
- 확인과 다운로드는 SSD Studio 서버에서 agent-loom의 `create_http_client`를 사용한다. agent-loom 기본 경로의 `network.json`을 요청마다 읽고, 파일이 없으면 시스템 프록시와 시스템 CA를 사용한다. 저장된 수동 프록시, 프록시 제외 목록, PEM CA 설정도 같은 정책을 따른다. Studio 시작 시 `SSD_STUDIO_GITHUB_TOKEN`을 환경에서 읽어 제거하고 비공개 저장소 확인에 필요한 GitHub API 요청에 사용한다.

## 폴더 선택 창

### 요청 수명과 화면 동작

[POST /dialogs/folder](architecture.md#42-rest-apistudio)는 에이전트 도구로 제공하지 않는다.

- 서버는 "폴더 선택 - SSD Studio" 창이 닫히면 선택 경로나 취소 시 null을 반환한다. `initial`은 최대 32,767자로 앞뒤 공백을 지운다.
- 한 번에 하나만 연다. 열린 동안에는 409 `dialog_open`을 반환한다. 연결을 0.5초마다 확인하며, 브라우저가 요청을 버리면 창을 닫고 잠금을 해제한다. 응답할 수 없는 오류는 기록한다. 취소 직후 1초 이내에 다시 누르면 409일 수 있다.
- 서버 정상 종료 시 요청 유예 시간이 지나면 취소를 요청한다. 요청 작업 취소나 예외가 발생하면 창을 닫고 종료를 기다리는 동안 최대 5초간 잠금을 유지한다.
- 프로젝트 추가 폼의 **찾아보기…**는 `/bootstrap`의 `host.os`가 `windows`일 때 표시한다. 경로 칸에서 따옴표를 제거해 초기 위치로 넘긴다. 대기 중 버튼과 등록을 비활성화하고 경로는 읽기 전용으로 둔다.
- 취소 버튼과 Escape는 폼을 유지하며 요청만 중단한다(`AbortSignal`). 폼이 사라져도 중단한다. 선택하면 경로만 채우고 등록은 사용자가 한다. 취소하면 기존 값을 유지하고 실패하면 경로 아래에 오류를 표시한다.

### Windows 구현

- `services/dialogs.py`의 `pick_folder(initial: Path | None, title: str, *, cancel: threading.Event | None = None) -> Path | None`: 서버 기계에 Windows 탐색기 형식 폴더 선택 창을 띄우고 고른 폴더를 돌려준다. 취소하면 None. 블로킹 호출이다(REST는 `asyncio.to_thread`로 부른다, 4.2). 서버가 사용자 데스크톱에서 `127.0.0.1`로만 돌기 때문에(4.1) 이 창이 브라우저를 쓰는 사용자 화면에 뜬다.
  - 구현: 표준 라이브러리 ctypes로 같은 프로세스에서 COM `IFileOpenDialog`를 부른다. `FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR`(서버의 현재 디렉터리를 바꾸지 않는다)이고, 결과는 `IShellItem::GetDisplayName(SIGDN_FILESYSPATH)`다. 탐색기와 같은 화면이라 주소 표시줄에 경로를 입력하거나 붙여 넣을 수 있다.
  - 받아들인 위험: 같은 프로세스의 `IFileDialog`는 다른 데스크톱 앱의 파일 창처럼 설치된 제3자 셸 확장(미리 보기, 아이콘 오버레이, 클라우드 동기화 등)을 서버 프로세스에 불러온다. 확장이 죽으면 서버도 함께 죽는다. 문제가 생기면 대화 상자만 자식 프로세스에서 띄우는 방식으로 바꾼다.
  - 쓰지 않는 것: 새 의존성, PowerShell `Add-Type`(회사 PC의 Constrained Language Mode가 막는다), tkinter(exe 번들에서 뺐다, 10절), 옛 트리 대화 상자(`SHBrowseForFolder`, .NET Framework `FolderBrowserDialog`).
  - 스레드: 호출마다 전용 스레드에서 `CoInitializeEx(COINIT_APARTMENTTHREADED)`부터 `CoUninitialize`까지 하고, 끝날 때까지 기다린다. 그 스레드는 모니터별 DPI(PMv2)로 창을 만든다.
  - 처음 폴더: `initial`이 있는 디렉터리의 절대 경로면 그 폴더에서 연다(`SetFolder`). 아니면 무시하고 Windows 기본 위치에서 연다.
  - 앞에 띄우기: 서버는 사용자 입력을 받지 않은 백그라운드 프로세스라 포그라운드 잠금에 걸린다. 그대로 열면 창이 브라우저 뒤에 숨는다(이 PC에서 확인했다). 그래서 보이지 않는 `WS_EX_TOPMOST | WS_EX_TOOLWINDOW` 소유자 창을 `Show`에 넘겨 대화 상자를 최상위 띠에 띄운다. 소유자 창은 그 스레드에서 만들고 없애며, 작업 표시줄 버튼은 없다. 소유자 창을 만들지 못하면 열지 않고 `UnavailableError`다(소유자 없이 열면 브라우저 뒤에 숨고 취소 신호도 닿지 않는다).
  - 위치와 포커스: 보이기 직전(`WM_SHOWWINDOW`. 스레드 `WH_CALLWNDPROCRET` 훅으로 받는다)에 대화 상자 창을 기억하고, 마우스 포인터가 있는 모니터의 작업 영역 가운데로 옮기고 훅을 뗀다(창이 저장해 둔 위치 대신). 훅을 걸지 못했으면 타이머가 소유자의 활성 팝업(`GW_ENABLEDPOPUP`)으로 찾는다. 훅과 타이머는 `Show`를 감싼 `try`/`finally` 안에서 걸고 뗀다. 보이면 `SetForegroundWindow`로 포커스를 준다. 거부되면 지금 포그라운드 창(방금 사용자가 누른 브라우저)의 입력 스레드에 잠깐 붙어(`AttachThreadInput`) 다시 시도하고 바로 뗀다. 그래도 거부되면 최상위로 보이기만 한다. 이미 취소 신호가 왔으면 포커스를 가져오지 않는다.
  - 취소 신호: `cancel`이 설정되면 열린 창에 `WM_COMMAND(IDCANCEL)`(Esc 키와 같은 명령)을 보내 닫는다. 0.1초 타이머로 확인하고, 창이 띄운 상자(오류 메시지 등)가 있으면 그것부터 닫히므로 닫힐 때까지 1초마다 맨 위 활성 창에 다시 보낸다. `IFileDialog::Close`는 이 타이머에서 부르면 `S_OK`만 돌려주고 창을 닫지 않아 쓰지 않는다.
  - 오류: Windows가 아니면 `UnsupportedError`(501 `unsupported`), COM 호출이 실패하면 `UnavailableError`(503 `unavailable`, HRESULT 포함)다.
