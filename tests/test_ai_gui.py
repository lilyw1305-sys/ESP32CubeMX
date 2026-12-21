"""Offline desktop smoke tests. No model services, CLI processes or real QSettings files."""
from threading import Event

import pytest

pytest.importorskip("pytestqt")
pytest.importorskip("PySide6")
from PySide6.QtCore import QSettings, QTimer, Qt
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox

from esp32cubemx.ai.settings import AISettings, load_settings
from esp32cubemx.core.contracts import ThemeMode
from esp32cubemx.core.drc import DRCEngine
from esp32cubemx.core.router import SignalRouter
from esp32cubemx.ui.ai_settings_dialog import AISettingsDialog
from esp32cubemx.ui import main_window


@pytest.fixture
def window(qtbot, tmp_path, monkeypatch):
    # Isolate all local settings and suppress any first-send networking.
    store = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(main_window, "qt_settings", lambda: store)
    for key in ("BASE_URL", "MODEL", "KEY"):
        monkeypatch.delenv("ESP32CUBEMX_AI_" + key, raising=False)
    w = main_window.MainWindow()
    monkeypatch.setattr(w, "_allow_replace", lambda: True)  # pytest-qt closes windows before fixture finalizers.
    qtbot.addWidget(w)
    w.show()
    w.ai_panel.show()
    yield w
    if w.ai_panel.busy:
        w.ai_panel.stop()
        qtbot.waitUntil(lambda: not w.ai_panel.busy)
    w._saved = w.project.model_copy(deep=True) if w.project is not None else None


def setup_request(w, *, consent=True):
    from esp32cubemx.ai.agent import AgentResult
    from esp32cubemx.ai.changeset import build_changeset

    panel = w.ai_panel
    panel.set_settings(AISettings(provider="ollama"))
    w._ai_store.setValue("ai/privacyNoticeV1", consent)
    calls = []

    def run(settings, original, draft, prompt, history, cancel):
        calls.append((prompt, len(history), draft is not None))
        data = (draft or original).model_copy(deep=True)
        if prompt == "assign":
            SignalRouter(w.hw_db).assign_signal(data, 4, "GPIO_OUTPUT")
        elif prompt == "follow":
            data.system.log_default_level = "DEBUG"
        checks = DRCEngine(w.hw_db, SignalRouter(w.hw_db))
        changes = build_changeset(original, data, w.hw_db, before_drc=checks.run_checks(original),
                                  after_drc=checks.run_checks(data))
        return AgentResult("答复：" + prompt, data, changes, "completed",
                           [*history, {"role": "user", "content": prompt}])
    panel._runner = run
    return panel, calls


def ask(qtbot, panel, text):
    panel.prompt.setPlainText(text)
    with qtbot.waitSignal(panel.idle, timeout=5000):
        panel.send_button.click()


def test_discovery_and_readonly(qtbot, window):
    w = window
    assert not w.ai_panel.guide.isHidden() and not w.ai_panel.send_button.isEnabled()
    menu_actions = w.menuBar().actions()  # Keep the QAction wrappers alive on PySide6 6.10.
    tools_menu = next(a.menu() for a in menu_actions if a.text() == "工具")
    assert {"AI 助手", "AI 设置"} <= {a.text() for a in tools_menu.actions()}
    p, calls = setup_request(w)
    before = w.project.model_copy(deep=True)
    ask(qtbot, p, "info")
    assert calls == [("info", 0, False)] and p.card.isHidden()
    assert "答复：info" in p.transcript.toPlainText() and w.project == before
    w.set_theme(ThemeMode.LIGHT)
    w.set_theme(ThemeMode.DARK)


def test_preview_accumulates_across_turns_then_apply_once_and_undo(qtbot, window):
    w = window
    baseline = w.project.model_copy(deep=True)
    p, calls = setup_request(w)
    ask(qtbot, p, "assign")
    assert not p.card.isHidden() and "GPIO4" in p.diff.toPlainText()
    assert "DRC" in p.diff.toPlainText()
    assert w.canvas._ai_preview_gpios == {4} and w.project == baseline and "*" not in w.windowTitle()
    ask(qtbot, p, "follow")
    assert calls[-1] == ("follow", 1, True)
    assert "GPIO4" in p.diff.toPlainText() and "DEBUG" in p.diff.toPlainText()
    assert w.project == baseline
    p.apply_button.click()
    assert 4 in w.project.pins and w.project.system.log_default_level == "DEBUG"
    assert "*" in w.windowTitle() and w._saved == baseline
    assert p.card.isHidden() and not w.canvas._ai_preview_gpios
    assert not p.undo_button.isHidden()
    p.apply()  # Cannot overwrite the undo point with a double-click.
    p.undo_button.click()
    assert w.project == baseline and "*" not in w.windowTitle() and p.undo_button.isHidden()


def test_discard_or_manual_edit_invalidates_previous_result(qtbot, window):
    w = window
    p, _ = setup_request(w)
    before = w.project.model_copy(deep=True)
    ask(qtbot, p, "assign")
    p.discard_button.click()
    assert p.card.isHidden() and w.project == before and not w.canvas._ai_preview_gpios
    ask(qtbot, p, "assign")
    w.project.meta.project_name = "manual_change"
    p.apply()  # Even before the rest of the window receives refresh_all.
    assert p.card.isHidden() and w.project.meta.project_name == "manual_change" and 4 not in w.project.pins
    ask(qtbot, p, "assign")
    p.apply_button.click()
    w.project.meta.project_name = "edit_after_apply"
    assert not w.undo_ai_changes()
    w.refresh_all()
    assert p.undo_button.isHidden() and 4 in w.project.pins


@pytest.mark.parametrize("action", ["stop", "switch", "close_window"])
def test_cancel_and_ignore_late_worker(qtbot, window, action):
    w = window
    p, _ = setup_request(w)
    release, entered = Event(), Event()
    old_runner = p._runner
    def slow(*args):
        entered.set()
        # A backend already returning may deliver a result after cancellation.
        release.wait(3)
        return old_runner(*args)
    p._runner = slow
    p.prompt.setPlainText("assign")
    try:
        p.send_button.click()
        qtbot.waitUntil(entered.is_set)
        assert p.busy and p.stop_button.isEnabled()
        if action == "switch":
            w._set_project(w.project.model_copy(deep=True))  # distinct document, identical contents
        elif action == "close_window":
            w.close()
            assert w.isVisible()   # no blocking wait or premature destruction
        else:
            p.stop_button.click()
        assert p._job.cancel.is_set()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not p.busy)
    assert 4 not in w.project.pins and p.card.isHidden()
    if action == "close_window":
        qtbot.waitUntil(lambda: not w.isVisible())
    if action == "switch":
        assert not p.transcript.toPlainText()


def test_first_use_refusal_sends_nothing_consent_persists(qtbot, window, monkeypatch):
    w = window
    p, calls = setup_request(w, consent=False)
    seen = []
    def respond(choice):
        def click():
            modal = QApplication.activeModalWidget()
            assert isinstance(modal, QMessageBox)
            seen.append(modal.text())
            next(b for b in modal.buttons() if b.text() == choice).click()
        QTimer.singleShot(0, click)
    p.prompt.setPlainText("info")
    respond("取消")
    p.send_button.click()
    assert calls == [] and not w._ai_store.value("ai/privacyNoticeV1", False, type=bool)
    respond("同意并发送")
    ask(qtbot, p, "info")
    assert len(calls) == 1 and w._ai_store.value("ai/privacyNoticeV1", False, type=bool)
    assert all("STA / AP" in text and "Ollama" in text for text in seen)
    def unexpected(*_):
        pytest.fail("consent appeared a second time")
    monkeypatch.setattr(QMessageBox, "exec", unexpected)
    ask(qtbot, p, "info")
    assert len(calls) == 2


def test_changing_provider_clears_pending_history(qtbot, window):
    p, _ = setup_request(window)
    ask(qtbot, p, "assign")
    p.set_settings(AISettings(provider="deepseek", api_key="temporary-test-key"))
    assert p.card.isHidden() and not p.transcript.toPlainText()
    assert not p._history and p._baseline is None and 4 not in window.project.pins


def test_settings_probe_and_session_key(qtbot, window):
    w = window
    dialog = AISettingsDialog(AISettings(), w._ai_store, w)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.provider.setCurrentIndex(dialog.provider.findData("codex-cli"))
    assert "gemini" in dialog.cli_status.text() and "codex" in dialog.cli_status.text()
    assert not dialog.key.isEnabled()
    dialog.provider.setCurrentIndex(dialog.provider.findData("deepseek"))
    dialog.key.setText("session-only")
    dialog._probe = lambda settings, cancel: "本地模拟完成"
    qtbot.mouseClick(dialog.test_button, Qt.MouseButton.LeftButton)
    qtbot.waitUntil(lambda: dialog._job is None)
    assert dialog.status.text() == "本地模拟完成"
    qtbot.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save), Qt.MouseButton.LeftButton)
    assert dialog.selected.api_key == "session-only"
    assert not load_settings(w._ai_store, environ={}).api_key


def test_real_agent_transport_seam_previews_validated_tool_call(qtbot, window, monkeypatch):
    """Exercise the production GUI -> agent/tool/DRC path with only the network replaced."""
    from esp32cubemx.ai import llm_client
    from esp32cubemx.ui.ai_assistant_panel import _run_request

    p, _ = setup_request(window)
    p._runner = _run_request
    replies = iter([
        {"role": "assistant", "tool_calls": [{"id": "a", "type": "function", "function": {
            "name": "assign_signal", "arguments": '{"gpio":4,"signal_id":"GPIO_OUTPUT","label":"LED"}',
        }}]},
        {"role": "assistant", "content": "已建议将 GPIO4 用作 LED。"},
    ])
    class FakeLLM:
        def __init__(self, _settings):
            pass

        def complete(self, messages, tools, *, cancel):
            assert not cancel.is_set()
            assert isinstance(messages, list) and tools
            return next(replies)
    monkeypatch.setattr(llm_client, "OpenAICompatibleClient", FakeLLM)
    ask(qtbot, p, "给 LED 分配 GPIO4")
    assert not p.card.isHidden() and p.apply_button.isEnabled() and 4 not in window.project.pins
    p.apply_button.click()
    assert window.project.pins[4].user_label == "LED"
    p.undo_button.click()
    assert 4 not in window.project.pins


def test_changed_env_destination_never_receives_old_context(qtbot, window, monkeypatch):
    p, calls = setup_request(window)
    ask(qtbot, p, "assign")
    monkeypatch.setenv("ESP32CUBEMX_AI_BASE_URL", "http://localhost:1234/v1")
    ask(qtbot, p, "info")
    assert calls[-1] == ("info", 0, False) and p.card.isHidden()
    assert "答复：assign" not in p.transcript.toPlainText()


def test_settings_cancels_inflight_probe_without_blocking(qtbot, window):
    dialog = AISettingsDialog(AISettings(provider="ollama"), window._ai_store, window)
    qtbot.addWidget(dialog)
    dialog.show()
    entered, release = Event(), Event()
    def slow(_settings, cancel):
        entered.set()
        release.wait(3)
        assert cancel.is_set()
        return "结束"
    dialog._probe = slow
    try:
        dialog.test_button.click()
        qtbot.waitUntil(entered.is_set)
        dialog.reject()
        assert dialog.isVisible() and dialog._job.cancel.is_set()
    finally:
        release.set()
    qtbot.waitUntil(lambda: not dialog.isVisible())


def test_apply_guard_rejects_credential_or_locked_pin_replacement(window):
    w = window
    w.router.assign_signal(w.project, 4, "GPIO_OUTPUT")
    w.router.set_pin_locked(w.project, 4, True)
    before = w.project.model_copy(deep=True)
    for field in ("wifi", "lock", "meta"):
        draft = before.model_copy(deep=True)
        if field == "wifi":
            draft.wifi.ap_password = "different"
        elif field == "lock":
            draft.pins.pop(4)
        else:
            draft.meta.author = "unexpected"
        assert not w.apply_ai_changes(draft, expected=before)
        assert w.project == before and not w.can_undo_ai_changes()
