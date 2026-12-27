"""OSC 133 hooks for correlating output with the originating shell and command."""

from __future__ import annotations

import re
from dataclasses import dataclass

_MARK = re.compile(
    r"\x1b\]133;([ACD])(?:;(-?\d{1,10}))?;sds=([a-f0-9]{16}):"
    r"(p\d{1,12}|[a-f0-9]{8})(?:\x07|\x1b\\)"
)


@dataclass(frozen=True)
class Marker:
    kind: str
    run: str
    code: int | None


def parse_marker(text: str, scope: str) -> Marker | None:
    match = _MARK.fullmatch(text)
    if match is None or match[3] != scope or (match[1] != "D" and match[2] is not None):
        return None
    return Marker(match[1], match[4], int(match[2]) if match[2] is not None else None)


BASH_LAUNCH = 'exec "$BASH" --rcfile <(printf "%s\n" "$1") -i'


def bash_init(scope: str, *, artifact: bool) -> str:
    initial_dir = "__sds_artifact_dir=$(builtin pwd -P) || exit 1\n" if artifact else ""
    return r"""
@initial_dir@
if [ -r /etc/profile ]; then . /etc/profile; fi
for __sds_profile in ~/.bash_profile ~/.bash_login ~/.profile; do
    if [ -r "$__sds_profile" ]; then . "$__sds_profile"; break; fi
done
unset __sds_profile
__sds_prompt_id=0
__sds_end() {
    local rc=$?
    if (( __sds_prompt_id )); then
        builtin printf '\033]133;D;%s;sds=@:p%s\007' "$rc" "$__sds_prompt_id"
    fi
    return "$rc"
}
__sds_prompt() {
    local rc=$?
    __sds_prompt_id=$((__sds_prompt_id + 1))
    builtin printf '\033]133;A;sds=@:p%s\007' "$__sds_prompt_id"
    return "$rc"
}
PROMPT_COMMAND=(__sds_end "${PROMPT_COMMAND[@]}" __sds_prompt)
shopt -s promptvars
PS0=$'\033]133;C;sds=@:p''${__sds_prompt_id}'$'\007'"${PS0-}"
""".replace("sds=@:", f"sds={scope}:").replace("@initial_dir@", initial_dir)


def powershell_init(scope: str, *, artifact: bool) -> str:
    initial_dir = "$global:__sdsArtifactDir = (Get-Location).Path\n" if artifact else ""
    return r"""
@initial_dir@
$global:__sdsPromptId = 0
$global:__sdsStarted = $false
$global:__sdsOriginalPrompt = (Get-Item Function:prompt).ScriptBlock
function global:__sdsOsc([string]$body) {
    [Console]::Write(([string][char]27 + ']133;' + $body + [char]7))
}
# PSReadLine 2.0 also calls AddToHistoryHandler while loading saved history.
if (Test-Path Function:PSConsoleHostReadLine) {
    $global:__sdsOriginalReadLine = (Get-Item Function:PSConsoleHostReadLine).ScriptBlock
    function global:PSConsoleHostReadLine {
        $sdsLine = & $global:__sdsOriginalReadLine
        if (-not [string]::IsNullOrWhiteSpace($sdsLine)) {
            $global:__sdsStarted = $true
            $global:__sdsBeforeCode = $LASTEXITCODE
            __sdsOsc "C;sds=@:p$global:__sdsPromptId"
        }
        $sdsLine
    }
}
function global:prompt {
    $sdsOk = $?
    if ($global:__sdsStarted) {
        $code = if ($sdsOk) { ';0' }
            elseif ($LASTEXITCODE -ne $global:__sdsBeforeCode -and $null -ne $LASTEXITCODE) {
                ";$LASTEXITCODE"
            }
            else { '' }
        __sdsOsc "D$code;sds=@:p$global:__sdsPromptId"
        $global:__sdsStarted = $false
    }
    $sdsPrompt = & $global:__sdsOriginalPrompt
    $global:__sdsPromptId++
    __sdsOsc "A;sds=@:p$global:__sdsPromptId"
    $sdsPrompt
}
""".replace("sds=@:", f"sds={scope}:").replace("@initial_dir@", initial_dir)
