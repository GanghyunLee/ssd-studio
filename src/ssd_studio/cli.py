"""Read data from a running, authenticated loopback Studio server."""

from __future__ import annotations

import argparse
import getpass
import http.client
import json
import os
import sys
from typing import cast
from urllib.parse import quote

_DEFAULT_PORT = 8765


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sds", description="실행 중인 SSD Studio 조회")
    parser.add_argument("--port", type=int, default=_DEFAULT_PORT, help="Studio REST API 포트")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("help", help="사용법 표시")
    commands.add_parser("projects", help="등록된 프로젝트 목록")
    commands.add_parser("terminals", help="터미널 목록")
    commands.add_parser("environments", help="실행 환경 목록")
    disks = commands.add_parser("disks", help="실행 환경의 디스크 목록")
    disks.add_argument("environment_id", help="sds environments에 표시되는 환경 ID")
    disks.add_argument("--refresh", action="store_true", help="디스크 목록 새로 조회")
    args = parser.parse_args(argv)
    if args.command in (None, "help"):
        parser.print_help()
        return 0
    port = cast("int", args.port)
    if not 1 <= port <= 65535:
        parser.error("--port는 1~65535여야 한다.")
    command = cast("str", args.command)
    path = f"/api/studio/{command}"
    if command == "disks":
        environment_id = quote(cast("str", args.environment_id), safe="")
        path = f"/api/studio/environments/{environment_id}/disks"
        if args.refresh:
            path += "?refresh=true"

    token = os.environ.get("SDS_TOKEN", "").strip()
    if not token and sys.stdin.isatty():
        try:
            token = getpass.getpass("sds 조회 토큰: ").strip()
        except (EOFError, KeyboardInterrupt):
            return 1
    if not token or not token.isascii() or not all(c.isalnum() or c in "-_" for c in token):
        print("Studio 설정에서 조회 토큰을 발급하고 SDS_TOKEN을 설정하세요.", file=sys.stderr)
        return 1

    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=130)
    try:
        connection.request("GET", path, headers={"Authorization": f"Bearer {token}"})
        with connection.getresponse() as response:
            if response.status in (401, 403):
                print("조회가 거부됐습니다. Studio 포트와 조회 토큰을 확인하세요.", file=sys.stderr)
                return 1
            if response.status != 200:
                print(f"Studio 조회 실패 (HTTP {response.status})", file=sys.stderr)
                return 1
            result = json.load(response)
    except (OSError, http.client.HTTPException, ValueError):
        print(f"127.0.0.1:{port}의 Studio 응답을 읽지 못했습니다.", file=sys.stderr)
        return 1
    finally:
        connection.close()
    # Windows의 리디렉션된 stdout에서도 JSON을 손실 없이 출력한다.
    print(json.dumps(result, indent=2, ensure_ascii=not sys.stdout.isatty()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
