"""WebView2 recovery. All controller access stays on the WinForms STA."""

from __future__ import annotations

import logging
import time
from contextlib import suppress
from typing import Any

from ssd_studio import webview_process as runtime

_LOG = logging.getLogger(__name__)
_FRAME = "window[Symbol.for('SSDStudio.frame')]"
_WARNING = (
    "화면 새로고침 시 입력 초안과 저장하지 않은 편집이 사라질 수 있습니다. "
    "Claude·로컬 작업은 중단될 수 있고, Codex와 위임 작업도 30초 안에 "
    "재연결하지 못하면 취소될 수 있습니다. 터미널 화면도 다시 연결됩니다."
)


class DisplayRecovery:
    """Idle until a native request or ProcessFailed. Pumped by the existing server timer."""

    def __init__(self, shell: Any, core: Any) -> None:
        self.shell = shell
        self.core = core
        self.env = core.Environment
        self.version = str(self.env.BrowserVersionString)
        self.enabled = True
        self.closed = False
        self.loaded = False
        self.settings_requested = False
        self.manual = False
        self.phase = "idle"
        self.started = 0.0
        self.previous_tick = 0.0
        self.next_check = 0.0
        self.attempts: list[float] = []
        self.misses = 0
        self.last_result = "기록 없음"
        self.gpu: int | None = None
        self.before: int | None = None
        self.replaced = False
        self.exited = ""
        self.gpu_exit = 0.0
        self.probe: Any = None
        self.frame = 0
        self.dialog: Any = None
        self.message = ""
        self.notice_until = 0.0
        self.silenced = False
        core.ProcessFailed += self.failed
        self.env.ProcessInfosChanged += self.remember_gpu

    def remember_gpu(self, *_: Any) -> None:
        # GetProcessInfos may not yet list a GPU at NavigationCompleted. Never
        # overwrite the last known PID before a pending exit has been verified.
        if self.loaded and not self.closed and self.gpu is None and self.phase == "idle":
            self.gpu = runtime.unique(self.snapshot(), "Gpu")

    def foreground(self) -> bool:
        import win32gui  # pyright: ignore[reportMissingImports]

        form = self.shell.form
        return (
            not self.closed
            and not self.shell.is_stopping()
            and form.Visible
            and form.Enabled
            and form.WindowState != self.shell.forms.FormWindowState.Minimized
            and win32gui.GetForegroundWindow() == form.Handle.ToInt64()
        )

    def active(self) -> bool:
        if not self.foreground() or self.dialog is not None or self.shell.confirming:
            return False
        try:
            import win32service  # pyright: ignore[reportMissingImports]

            win32service.OpenInputDesktop(0, False, 1).CloseDesktop()
            return True
        except Exception:
            return False

    def snapshot(self) -> list[tuple[str, int]]:
        try:
            return runtime.processes(self.env)
        except Exception:
            return []

    def log(self, reason: str) -> None:
        items = self.snapshot()
        details = {}
        with suppress(Exception):
            details = runtime.diagnostics(items)
        form = self.shell.form
        _LOG.info(
            "WebView2 runtime=%s reason=%s phase=%s elapsed=%.1fs visible=%s window=%s "
            "foreground=%s missed=%s gpu_before=%s gpu_now=%s attempts=%d %s",
            self.version,
            reason,
            self.phase,
            time.monotonic() - self.started if self.started else 0,
            form.Visible,
            form.WindowState,
            self.foreground(),
            self.misses,
            self.before,
            runtime.unique(items, "Gpu"),
            len(self.attempts),
            details,
        )

    def reset(self) -> None:
        self.phase = "idle"
        self.probe = None
        self.started = self.next_check = 0
        self.before = None
        self.misses = 0
        self.replaced = False
        self.manual = False

    def navigating(self) -> None:
        self.loaded = False
        self.reset()
        self.settings_requested = False
        self.message = ""

    def navigated(self, success: bool) -> None:
        self.loaded = True
        if success:
            self.silenced = False
            self.exited = ""
            self.gpu = runtime.unique(self.snapshot(), "Gpu")
        else:
            self.message = "화면 탐색에 실패했습니다."

    def request(self, *, button: bool = False) -> None:
        if not button and self.notice_until > time.monotonic():
            self.settings_requested = True
            return
        if self.exited:
            self.message = "웹 프로세스가 종료되어 GPU 교체로는 복구할 수 없습니다."
            return
        if self.loaded and self.phase in ("idle", "suspect") and self.dialog is None:
            self.manual = True

    def failed(self, _sender: Any, args: Any) -> None:
        if self.closed or self.shell.is_stopping():
            return
        kind = str(args.ProcessFailedKind)
        reason = "unknown"
        with suppress(Exception):
            reason = str(args.Reason)
        now = time.monotonic()
        if kind == "RenderProcessUnresponsive":
            if self.phase != "idle" or self.silenced:
                return
            if self.enabled and self.loaded and self.active():
                self.phase = "suspect"
                self.started = now
        elif kind == "GpuProcessExited":
            self.gpu_exit = now
            if self.replaced:
                self.before = self.gpu
                self.replaced = False
                self.probe = None
            if self.phase not in ("manual", "gpu") and self.loaded and not self.exited:
                self.reset()
                self.before = self.gpu
                self.phase = "gpu"
                self.started = now
        elif kind in ("BrowserProcessExited", "RenderProcessExited"):
            # The page that handles popup actions can no longer receive them.
            self.shell.dispose_task_notifications()
            self.reset()
            if self.exited != "BrowserProcessExited":
                self.exited = kind
            self.message = (
                "WebView2 브라우저가 종료됐습니다. 새로고침을 선택하면 내장 창을 다시 만듭니다."
                if self.exited == "BrowserProcessExited"
                else "화면 렌더러가 종료됐습니다. 화면을 새로고침할 수 있습니다."
            )
        self.log(f"{kind}/{reason}")

    def tick(self) -> None:
        if self.closed or self.shell.is_stopping() or self.dialog is not None:
            return
        now = time.monotonic()
        if self.notice_until and now >= self.notice_until:
            self.shell.form.Text = self.original_title
            self.notice_until = 0
        if not (self.manual or self.message or self.settings_requested or self.phase != "idle"):
            return
        if now < self.next_check and not self.manual:
            return
        gap = now - self.previous_tick
        self.previous_tick = now
        self.next_check = now + 0.5
        if not self.active() or (gap > 10 and self.probe is not None):
            if self.phase == "suspect" or self.manual:
                self.reset()
            elif self.phase != "idle":
                self.started = self.verify_at = now
                self.probe = None
            return
        if self.message or self.settings_requested:
            message = self.message
            self.message = ""
            self.settings_requested = False
            self.manual = False
            if self.phase == "suspect":
                self.reset()
            self.show_dialog(message)
            return
        try:
            if self.manual:
                self.start_manual(now)
            elif self.phase == "suspect":
                self.check_renderer(now)
            elif self.phase != "idle":
                self.verify(now)
        except Exception as exc:
            self.finish(False, type(exc).__name__)

    def redraw(self) -> None:
        controller = self.shell.controller
        try:
            controller.IsVisible = False
        finally:
            controller.IsVisible = True
        controller.NotifyParentWindowPositionChanged()
        self.shell.form.Invalidate(True)
        self.shell.focus()

    def start_manual(self, now: float) -> None:
        self.reset()
        self.phase = "manual"
        self.started = now
        self.before = runtime.unique(self.snapshot(), "Gpu")
        self.log("shortcut-or-button")
        # A failure of the gentler redraw must not disable the manual shortcut.
        with suppress(Exception):
            self.redraw()
        if self.gpu_exit and now - self.gpu_exit < 10:
            self.finish(False, "gpu-restarting")
            return
        if self.before is None:
            self.finish(False, "no-unique-gpu")
            return
        result = runtime.restart_gpu(
            self.core,
            self.shell.profile,
            self.before,
            lambda: (
                self.active()
                and self.phase == "manual"
                and self.gpu_exit < now
                and not self.shell.is_stopping()
            ),
        )
        if result != "requested":
            self.finish(False, result)

    def check_renderer(self, now: float) -> None:
        if not self.enabled or not self.loaded:
            self.reset()
            return
        if self.probe is None:
            self.probe = self.core.ExecuteScriptAsync("document.visibilityState")
            self.sample_at = now + 5
            return
        if self.probe.IsCompleted:
            self.log("renderer-replied" if not self.probe.IsFaulted else "probe-unavailable")
            self.reset()
            return
        if now < self.sample_at:
            return
        self.sample_at = now + 5
        self.misses += 1
        if self.misses < 3:
            return
        self.attempts = [t for t in self.attempts if now - t < 600]
        if len(self.attempts) >= 2 or (self.attempts and now - self.attempts[-1] < 60):
            self.finish(False, "rate-limit")
            return
        self.attempts.append(now)
        self.phase = "redraw"
        self.log("renderer-timeout")
        self.redraw()
        self.probe = None
        self.verify_at = now

    def verify(self, now: float) -> None:
        if self.phase in ("manual", "gpu") and not self.replaced:
            self.gpu = runtime.unique(self.snapshot(), "Gpu")
            if self.gpu and self.before and self.gpu != self.before:
                self.replaced = True
                self.log("gpu-replaced")
            elif now - self.started >= 15:
                self.finish(False, "gpu-unconfirmed")
                return
            else:
                return
        since = self.verify_at if self.phase == "redraw" else self.started
        if now - since >= 15:
            self.finish(False, "frame-unconfirmed")
            return
        if self.probe is None:
            self.frame += 1
            self.reading = False
            self.probe = self.core.ExecuteScriptAsync(
                f"requestAnimationFrame(()=>{{{_FRAME}={self.frame}}});true"
            )
        elif self.probe.IsCompleted:
            if self.probe.IsFaulted or self.probe.IsCanceled:
                self.finish(False, "probe-failed")
            elif self.reading and self.probe.Result == "true":
                if self.replaced and runtime.unique(self.snapshot(), "Gpu") != self.gpu:
                    self.finish(False, "gpu-changed-again")
                    return
                self.finish(True, "frame-replied")
            else:
                self.reading = True
                self.probe = self.core.ExecuteScriptAsync(f"{_FRAME}==={self.frame}")

    def finish(self, ok: bool, reason: str) -> None:
        self.log(reason)
        manual = self.phase == "manual"
        notify = manual or self.enabled
        self.reset()
        status = "프레임 응답 확인" if ok else "복구 미확인"
        self.last_result = time.strftime("%H:%M:%S ") + status
        if not notify:
            return
        if ok:
            if manual:
                self.silenced = False
            if not self.notice_until:
                self.original_title = self.shell.form.Text
            self.shell.form.Text = f"{self.original_title} · {status}"
            self.notice_until = time.monotonic() + 6
        else:
            if reason == "rate-limit":
                self.silenced = True
            self.message = (
                "반복 장애로 자동 복구를 중지했습니다."
                if reason == "rate-limit"
                else "GPU 교체 또는 프레임 응답을 확인하지 못했습니다."
            )

    def show_dialog(self, message: str) -> None:
        from System.Drawing import Size  # pyright: ignore[reportMissingImports]

        forms = self.shell.forms
        dialog = forms.Form()
        dialog.Text = "SSD Studio 화면 복구"
        dialog.StartPosition = forms.FormStartPosition.CenterParent
        dialog.ShowInTaskbar = False
        dialog.MinimizeBox = dialog.MaximizeBox = False
        dialog.AutoSize = True
        dialog.AutoSizeMode = forms.AutoSizeMode.GrowAndShrink
        layout = forms.FlowLayoutPanel()
        layout.FlowDirection = forms.FlowDirection.TopDown
        layout.AutoSize = True
        layout.WrapContents = False
        layout.Padding = forms.Padding(15)
        dialog.Controls.Add(layout)
        label = forms.Label()
        label.AutoSize = True
        label.MaximumSize = Size(int(445 * getattr(dialog, "DeviceDpi", 96) / 96), 0)
        label.Text = (
            (message or "Ctrl+Shift+R로 페이지를 유지하면서 GPU 교체를 요청합니다.")
            + f"\n최근 결과 · {self.last_result}\n\n"
            + _WARNING
        )
        layout.Controls.Add(label)
        auto = forms.CheckBox()
        auto.AutoSize = True
        auto.Text = "이 창에서 렌더러 무응답 시 자동 재출력"
        auto.Checked = self.enabled
        if self.silenced:
            auto.Text += " (반복 장애로 일시 중지, 수동 복구 후 재개)"
        layout.Controls.Add(auto)
        row = forms.FlowLayoutPanel()
        row.AutoSize = True
        row.WrapContents = False
        layout.Controls.Add(row)
        for text, result in [
            ("다시 시도" if message else "화면 복구", forms.DialogResult.Retry),
            ("화면 새로고침", forms.DialogResult.Yes),
            ("취소" if message else "\N{MULTIPLICATION SIGN}", forms.DialogResult.Cancel),
        ]:
            if self.exited and result == forms.DialogResult.Retry:
                continue
            button = forms.Button()
            button.Text = text
            button.AutoSize = True
            button.DialogResult = result
            if result == forms.DialogResult.Cancel:
                if not message:
                    button.AccessibleName = "닫기"
                dialog.CancelButton = button
                dialog.AcceptButton = button
            row.Controls.Add(button)
        self.dialog = dialog
        try:
            choice = dialog.ShowDialog(self.shell.form)
            if not self.enabled and auto.Checked:
                self.silenced = False
            self.enabled = auto.Checked
        finally:
            self.dialog = None
            dialog.Dispose()
            self.shell.sync_recovery_key()
        if self.closed or self.shell.is_stopping():
            return
        if choice == forms.DialogResult.Yes:
            self.reset()
            if self.exited == "BrowserProcessExited":
                self.shell.rebuild()
            else:
                try:
                    self.core.Reload()
                except Exception:
                    self.message = "화면 새로고침을 시작하지 못했습니다."
        elif choice == forms.DialogResult.Retry:
            self.request(button=True)

    def close(self) -> None:
        self.closed = True
        if self.notice_until and not self.shell.is_stopping():
            self.shell.form.Text = self.original_title
            self.notice_until = 0
        self.reset()
        if self.dialog is not None:
            self.dialog.Close()
        with suppress(Exception):
            self.core.ProcessFailed -= self.failed
        with suppress(Exception):
            self.env.ProcessInfosChanged -= self.remember_gpu
