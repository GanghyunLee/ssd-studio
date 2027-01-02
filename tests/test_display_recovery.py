from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from ssd_studio import desktop, display_recovery
from ssd_studio import webview_process as runtime
from ssd_studio.display_recovery import DisplayRecovery


def task(*, done=False, result="true"):
    return SimpleNamespace(IsCompleted=done, IsFaulted=False, IsCanceled=False, Result=result)


def event(kind):
    return SimpleNamespace(ProcessFailedKind=kind, Reason="Unexpected", Description="SECRET")


def process(kind, pid):
    return SimpleNamespace(Kind=kind, ProcessId=pid)


@pytest.fixture
def view(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(
        display_recovery,
        "time",
        SimpleNamespace(monotonic=lambda: now[0], strftime=lambda _: "12:30:00 "),
    )
    shell = MagicMock(confirming=False)
    shell.form.Text = "Studio"
    shell.is_stopping.return_value = False
    core = MagicMock()
    core.Environment.BrowserVersionString = "159"
    core.Environment.GetProcessInfos.return_value = [process("Gpu", 13)]
    core.ExecuteScriptAsync.return_value = task()
    monkeypatch.setattr(runtime, "diagnostics", lambda _: {})
    restart = Mock(return_value="requested")
    monkeypatch.setattr(runtime, "restart_gpu", restart)
    recovery = DisplayRecovery(shell, core)
    monkeypatch.setattr(recovery, "foreground", Mock(return_value=True))
    monkeypatch.setattr(recovery, "active", Mock(return_value=True))
    monkeypatch.setattr(recovery, "show_dialog", Mock())
    recovery.navigated(True)

    def step(seconds=0.5):
        now[0] += seconds
        recovery.tick()

    return recovery, restart, step


def test_idle_and_temporary_renderer_delay(view):
    r, restart, step = view
    step(30)
    r.core.ExecuteScriptAsync.assert_not_called()
    r.failed(None, event("RenderProcessUnresponsive"))
    step()
    step(5)
    step(5)
    assert r.misses == 2
    r.probe.IsCompleted = True
    step()
    assert r.phase == "idle"
    restart.assert_not_called()
    r.shell.form.Invalidate.assert_not_called()


def test_unresponsive_only_redraws_and_checks_new_frame(view):
    r, restart, step = view
    r.failed(None, event("RenderProcessUnresponsive"))
    step()
    for _ in range(3):
        step(5)
    r.shell.form.Invalidate.assert_called_once()
    assert r.phase == "redraw"
    r.core.ExecuteScriptAsync.return_value = task(done=True)
    step()
    step()
    step()
    assert "프레임 응답 확인" in r.last_result
    restart.assert_not_called()
    r.core.Reload.assert_not_called()


def test_one_failed_redraw_preserves_automatic_recovery_preference(view):
    r, restart, step = view
    r.failed(None, event("RenderProcessUnresponsive"))
    step()
    for _ in range(6):
        step(5)
    step()
    r.show_dialog.assert_called_once()
    assert r.enabled and not r.silenced
    restart.assert_not_called()


@pytest.mark.parametrize("reason", ["background", "resume", "navigation", "disabled", "close"])
def test_pause_or_stop_cancels_suspicion(view, reason):
    r, restart, step = view
    r.enabled = reason != "disabled"
    r.failed(None, event("RenderProcessUnresponsive"))
    step()
    if reason == "background":
        r.active.return_value = False
    elif reason == "navigation":
        r.navigating()
    elif reason == "resume":
        step(30)
    elif reason == "close":
        r.close()
    for _ in range(5):
        step(5)
    r.shell.form.Invalidate.assert_not_called()
    r.show_dialog.assert_not_called()
    restart.assert_not_called()


@pytest.mark.parametrize("age", [[20], [200, 100]])
def test_automatic_recovery_budget(view, age):
    r, restart, step = view
    r.attempts = [1000 - n for n in age]
    r.failed(None, event("RenderProcessUnresponsive"))
    step()
    for _ in range(3):
        step(5)
    step()
    r.show_dialog.assert_called_once()
    assert r.silenced and r.enabled
    r.failed(None, event("RenderProcessUnresponsive"))
    assert r.phase == "idle"
    r.failed(None, event("GpuProcessExited"))
    r.finish(True, "frame-replied")
    assert r.silenced
    r.navigated(False)
    assert r.silenced
    r.navigated(True)
    assert not r.silenced and r.enabled
    r.shell.form.Invalidate.assert_not_called()
    restart.assert_not_called()


@pytest.mark.parametrize("manual", [False, True])
def test_gpu_recreation_requires_new_frame_and_never_kills_twice(view, manual):
    r, restart, step = view
    if manual:
        r.request()
        r.request()
        step()
    r.failed(None, event("GpuProcessExited"))
    r.request()
    step()
    r.core.Environment.GetProcessInfos.return_value = [process("Gpu", 21)]
    step()
    assert r.replaced and r.last_result == "기록 없음"
    step(8)
    step(8)
    assert "미확인" in r.last_result
    assert restart.call_count == int(manual)
    r.core.Reload.assert_not_called()


def test_manual_success_logs_only_safe_fields(view, caplog):
    caplog.set_level(logging.INFO)
    r, restart, step = view
    r.enabled = False
    r.request()
    step()
    r.failed(None, event("GpuProcessExited"))
    r.core.Environment.GetProcessInfos.return_value = [process("Gpu", 21)]
    r.core.ExecuteScriptAsync.return_value = task(done=True)
    for _ in range(3):
        step()
    assert "프레임 응답 확인" in r.last_result
    assert "gpu_before=13 gpu_now=21" in caplog.text
    assert "SECRET" not in caplog.text
    restart.assert_called_once()
    r.core.Reload.assert_not_called()


def test_shutdown_during_manual_recovery_and_cleanup(view):
    r, restart, step = view
    r.request()
    step()
    r.shell.is_stopping.return_value = True
    assert not restart.call_args.args[-1]()
    failed = r.core.ProcessFailed
    changed = r.env.ProcessInfosChanged
    step(20)
    r.close()
    r.show_dialog.assert_not_called()
    failed.__isub__.assert_called_once()
    changed.__isub__.assert_called_once()
    assert r.probe is None


def test_failed_access_and_no_exception_body_in_log(view, caplog):
    caplog.set_level(logging.INFO)
    r, restart, step = view
    restart.side_effect = OSError("SECRET")
    r.request()
    step()
    step()
    assert "OSError" in caplog.text and "SECRET" not in caplog.text
    r.show_dialog.assert_called_once()
    r.core.Reload.assert_not_called()


@pytest.mark.parametrize("kind", ["RenderProcessExited", "BrowserProcessExited"])
def test_exit_requires_user_choice(view, kind):
    r, restart, step = view
    r.failed(None, event(kind))
    r.shell.dispose_task_notifications.assert_called_once()
    step()
    r.show_dialog.assert_called_once()
    r.core.Reload.assert_not_called()
    r.shell.rebuild.assert_not_called()
    restart.assert_not_called()


def test_native_key_is_consumed_once_and_timers_disposed():
    shell = desktop._DesktopWindow("http://127.0.0.1", Mock(), lambda: False, Mock())
    shell.forms = MagicMock()
    shell.forms.Control.ModifierKeys = 0x30000
    recovery = MagicMock()
    shell.recovery = recovery
    args = SimpleNamespace(
        VirtualKey=82,
        KeyEventKind="KeyDown",
        Handled=False,
        PhysicalKeyStatus=SimpleNamespace(WasKeyDown=False),
    )
    shell.accelerator(None, args)
    assert args.Handled
    args.PhysicalKeyStatus.WasKeyDown = True
    shell.accelerator(None, args)
    args.PhysicalKeyStatus.WasKeyDown = False
    recovery.foreground.return_value = False
    shell.accelerator(None, args)
    recovery.request.assert_called_once()
    shell.timer = MagicMock()
    shell.server_timer = MagicMock()
    shell.on_closed()
    recovery.close.assert_called_once()
    for timer in (shell.timer, shell.server_timer):
        timer.Stop.assert_called_once()
        timer.Dispose.assert_called_once()


@pytest.mark.parametrize(
    "case",
    [
        "good",
        "wrong-profile",
        "other-host",
        "renderer",
        "wrong-parent",
        "wrong-image",
        "reused",
        "missing",
        "multiple",
        "exited",
        "changed",
        "shutdown",
        "not-gpu",
    ],
)
def test_pinned_gpu_only(monkeypatch, case):
    core = MagicMock(BrowserProcessId=22)
    env = core.Environment
    profile = Path("private")
    env.UserDataFolder = "shared" if case == "wrong-profile" else "private"
    items = [process("Browser", 22), process("Gpu", 33)]
    if case == "renderer":
        items[-1].Kind = "Renderer"
    if case == "missing":
        items.pop()
    if case == "multiple":
        items.append(process("Gpu", 44))
    env.GetProcessInfos.side_effect = [items, [] if case == "changed" else items]
    image = str(Path("runtime") / "msedgewebview2.exe")
    ids = {
        os.getpid(): runtime.Identity(0, 1, "studio"),
        22: runtime.Identity(4 if case == "other-host" else os.getpid(), 2, image),
        33: runtime.Identity(
            12 if case == "wrong-parent" else 22,
            10**20 if case == "reused" else 3,
            "edge.exe" if case == "wrong-image" else image,
        ),
    }
    opened = []
    closed = []

    @contextmanager
    def handles(pid, *, terminate=False):
        opened.append(pid)
        assert terminate == (pid == 33)
        try:
            yield pid
        finally:
            closed.append(pid)

    def identity(pid):
        if pid == 33 and case == "exited" and env.GetProcessInfos.call_count == 2:
            return replace(ids[pid], created=9)
        return ids[pid]

    kill = Mock()
    monkeypatch.setattr(runtime, "_open", handles)
    monkeypatch.setattr(runtime, "_identity", identity)
    monkeypatch.setattr(runtime, "_gpu_switch", lambda _: case != "not-gpu")
    monkeypatch.setattr(runtime, "_terminate", kill)
    runtime.restart_gpu(core, profile, 33, lambda: case != "shutdown")
    assert closed == opened[::-1]
    if case == "good":
        kill.assert_called_once_with(33)
    else:
        kill.assert_not_called()


def test_shortcut_during_notice_opens_options_without_restarting_again(view):
    r, restart, step = view
    r.request()
    step()
    r.core.Environment.GetProcessInfos.return_value = [process("Gpu", 55)]
    r.core.ExecuteScriptAsync.return_value = task(done=True)
    for _ in range(3):
        step()
    result = r.last_result
    assert r.notice_until
    r.request()
    step()
    r.show_dialog.assert_called_once()
    restart.assert_called_once()
    assert r.last_result == result
    r.close()
    assert r.shell.form.Text == "Studio"


def test_rebuild_failure_cancel_and_native_retry(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "win32api", SimpleNamespace(GetAsyncKeyState=lambda _: 0))
    shell = desktop._DesktopWindow("http://127.0.0.1", Mock(), lambda: False, Mock())
    shell.forms = MagicMock()
    shell.form = shell.forms.Form.ActiveForm
    shell.ready = True
    shell.renew_url = Mock(return_value="http://127.0.0.1/new")
    shell.begin_creation = Mock(side_effect=[OSError(), None])
    shell.retry_rebuild = True
    shell.finish_close()
    assert shell.offer_rebuild and not shell.rebuilding
    shell.forms.MessageBox.Show.return_value = shell.forms.DialogResult.Cancel
    shell.finish_close()
    assert not shell.offer_rebuild and not shell.retry_rebuild
    key = SimpleNamespace(KeyValue=82, Control=True, Shift=True, Alt=False, Handled=False)
    shell.key_down(None, key)
    shell.finish_close()
    assert key.Handled and not shell.key_held
    shell.key_down(None, key)
    shell.forms.MessageBox.Show.return_value = shell.forms.DialogResult.Retry
    shell.finish_close()
    shell.finish_close()
    assert shell.rebuilding and shell.begin_creation.call_count == 2


@pytest.mark.parametrize("success", [False, True])
def test_rebuilt_controller_retains_window_budget_and_waits_for_navigation(success):
    shell = desktop._DesktopWindow("http://127.0.0.1", Mock(), lambda: False, Mock())
    shell.ready = True
    shell.controller = MagicMock()
    shell.configure_core(MagicMock())
    assert shell.recovery is not None
    shell.recovery.attempts = [100, 250]
    shell.recovery.silenced = True
    shell.recovery.last_result = "복구 미확인"
    shell.dispose_view()
    shell.controller = MagicMock()
    shell.configure_core(MagicMock())
    assert shell.recovery is not None
    assert shell.recovery.silenced
    shell.on_navigated(None, SimpleNamespace(IsSuccess=success))
    assert shell.recovery.silenced == (not success)
    assert shell.recovery.attempts == [100, 250]
    assert shell.recovery.last_result == "복구 미확인"


def test_foreground_gate_rejects_hidden_minimized_and_other_apps(view, monkeypatch):
    import sys

    r, _, _ = view
    form = r.shell.form
    form.Visible = form.Enabled = True
    form.Handle.ToInt64.return_value = 41
    form.WindowState = "Normal"
    r.shell.forms.FormWindowState.Minimized = "Minimized"
    api = SimpleNamespace(GetForegroundWindow=Mock(return_value=41))
    monkeypatch.setitem(sys.modules, "win32gui", api)
    assert DisplayRecovery.foreground(r)
    form.Visible = False
    assert not DisplayRecovery.foreground(r)
    form.Visible = True
    form.WindowState = "Minimized"
    assert not DisplayRecovery.foreground(r)
    form.WindowState = "Normal"
    api.GetForegroundWindow.return_value = 42
    assert not DisplayRecovery.foreground(r)


def test_desktop_settings_requires_a_gesture_from_studio():
    origin = "http://127.0.0.1:8765"
    shell = desktop._DesktopWindow(origin, Mock(), lambda: False, Mock())
    r = MagicMock(settings_requested=False)
    shell.recovery = r
    frame = SimpleNamespace(Source=origin)
    args = SimpleNamespace(
        OriginalSourceFrameInfo=frame,
        Handled=False,
        IsUserInitiated=False,
        Uri=origin + "/_studio/display-recovery",
    )
    shell.on_new_window(None, args)
    assert args.Handled and not r.settings_requested
    args.IsUserInitiated = True
    frame.Source = "http://localhost:1234"
    shell.on_new_window(None, args)
    assert not r.settings_requested
    frame.Source = origin
    shell.on_new_window(None, args)
    assert r.settings_requested
    r.request.assert_not_called()
