"""agent-loom 연동 계층 (docs/architecture.md 6).

`agent_*` 패키지를 import하는 유일한 패키지다. `services/`, `terminal/`, `safety/`는 이 패키지를
import하지 않는다. 앱 팩토리는 `ssd_studio.agent.mount.install_agent`만 호출한다.
"""
