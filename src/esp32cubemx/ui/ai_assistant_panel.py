"""Model-agnostic, draft-only assistant for the Qt workbench."""
from threading import Event
from urllib.parse import urlsplit

from PySide6.QtCore import QThread, Qt, Signal, Slot
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QDockWidget, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from ..ai.providers import PROVIDERS
from ..ai.settings import resolve_settings


class TaskThread(QThread):
    """The worker only receives snapshots and a cancellation event, never widgets."""
    def __init__(self, task, parent):
        super().__init__(parent)
        self.task = task
        self.cancel = Event()
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.task(self.cancel)
        except Exception as exc:
            # Do not render tracebacks, raw subprocess output, requests or headers.
            from ..ai.llm_client import LLMError

            if isinstance(exc, LLMError) or type(exc).__module__ == "esp32cubemx.ai.cli_backends":
                self.error = str(exc)
            else:
                self.error = "操作未完成。请检查模型设置，或换一个支持工具调用的模型再试。"
        finally:
            self.task = None


def _run_request(settings, original, draft, prompt, history, cancel):
    if settings.provider in {"gemini-cli", "codex-cli"}:
        from ..ai.cli_backends import run_cli_agent

        return run_cli_agent(
            draft if draft is not None else original, prompt, settings.provider,
            original=original, cancel_event=cancel, history=history,
        )
    from ..ai.agent import run_agent
    from ..ai.llm_client import OpenAICompatibleClient

    return run_agent(
        original, prompt, OpenAICompatibleClient(settings),
        draft=draft, history=history, cancel=cancel,
    )


def _configured(settings):
    if settings.provider in {"gemini-cli", "codex-cli"}:
        return True
    preset = PROVIDERS.get(settings.provider)
    return bool(preset and settings.base_url and settings.model
                and (settings.api_key or not preset.requires_key))


def backend_label(settings):
    if settings.provider not in PROVIDERS:
        return settings.provider
    try:
        host = urlsplit(settings.base_url).hostname
    except ValueError:
        host = None
    name = PROVIDERS[settings.provider].label
    return f"{name} · {host}" if host else name


class AIAssistantPanel(QDockWidget):
    settings_requested = Signal()
    idle = Signal()
    preview_pins = Signal(object)

    def __init__(self, window, settings):
        super().__init__("AI 助手", window)
        self.setObjectName("aiAssistantDock")
        self.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        self._window = window
        self._settings = settings
        self._runner = _run_request
        self._baseline = None
        self._conversation_backend = None
        self._draft = None
        self._history = ()
        self._result = None
        self._job = None
        self._epoch = 0
        self._job_epoch = -1

        body = QWidget()
        body.setMinimumWidth(290)
        layout = QVBoxLayout(body)
        heading = QHBoxLayout()
        self.provider_label = QLabel()
        self.provider_label.setTextFormat(Qt.TextFormat.PlainText)
        self.provider_label.setObjectName("aiProvider")
        self.settings_button = QPushButton("AI 设置")
        self.settings_button.clicked.connect(self.settings_requested)
        heading.addWidget(self.provider_label, 1)
        heading.addWidget(self.settings_button)
        layout.addLayout(heading)
        self.guide = QLabel()
        self.guide.setWordWrap(True)
        self.guide.setObjectName("aiGuide")
        layout.addWidget(self.guide)
        self.transcript = QPlainTextEdit()
        self.transcript.setObjectName("aiTranscript")
        self.transcript.setAccessibleName("对话记录")
        self.transcript.setReadOnly(True)
        self.transcript.setMaximumBlockCount(1200)
        self.transcript.setPlaceholderText("例如：“串口已经焊好别动，看看哪些引脚适合接 I²C 传感器。”")
        layout.addWidget(self.transcript, 3)

        self.card = QFrame()
        self.card.setObjectName("aiChangesCard")
        card_box = QVBoxLayout(self.card)
        self.card_title = QLabel("待应用的变更")
        self.card_title.setObjectName("aiCardTitle")
        card_box.addWidget(self.card_title)
        self.diff = QPlainTextEdit()
        self.diff.setObjectName("aiDiff")
        self.diff.setReadOnly(True)
        self.diff.setAccessibleName("变更差异和 DRC 前后对比")
        card_box.addWidget(self.diff)
        controls = QHBoxLayout()
        self.apply_button = QPushButton("应用")
        self.apply_button.setObjectName("primaryActionButton")
        self.apply_button.clicked.connect(self.apply)
        self.discard_button = QPushButton("放弃")
        self.discard_button.clicked.connect(self.discard)
        controls.addWidget(self.apply_button)
        controls.addWidget(self.discard_button)
        card_box.addLayout(controls)
        layout.addWidget(self.card, 2)
        self.undo_button = QPushButton("撤销 AI 修改")
        self.undo_button.clicked.connect(window.undo_ai_changes)
        layout.addWidget(self.undo_button)

        self.prompt = QPlainTextEdit()
        self.prompt.setObjectName("aiPrompt")
        self.prompt.setAccessibleName("对 AI 助手的要求")
        self.prompt.setMaximumHeight(78)
        self.prompt.setPlaceholderText("描述需求；Ctrl+Enter 发送")
        self.prompt.textChanged.connect(self._update_actions)
        layout.addWidget(self.prompt)
        send_row = QHBoxLayout()
        self.progress = QLabel()
        self.progress.setObjectName("aiProgress")
        self.progress.setWordWrap(True)
        self.stop_button = QPushButton("停止")
        self.stop_button.clicked.connect(self.stop)
        self.send_button = QPushButton("发送")
        self.send_button.setObjectName("primaryActionButton")
        self.send_button.clicked.connect(self.send)
        send_row.addWidget(self.progress, 1)
        send_row.addWidget(self.stop_button)
        send_row.addWidget(self.send_button)
        layout.addLayout(send_row)
        self.setWidget(body)
        self._send_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self.prompt)
        self._send_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self._send_shortcut.activated.connect(self.send)
        self._sync_card()
        self._update_actions()

    @property
    def busy(self):
        return self._job is not None

    @property
    def settings(self):
        return self._settings

    def set_settings(self, settings):
        if settings != self._settings:
            self.reset_project()  # Never send another provider the previous conversation.
            self._settings = settings
        self._update_actions()

    def _say(self, who, text):
        self.transcript.appendPlainText(f"{who}\n{text}\n")

    def _clear_pending(self):
        self._baseline = self._draft = self._result = None
        self._conversation_backend = None
        self._history = ()
        self._sync_card()

    def reset_project(self):
        self._epoch += 1
        self.stop()
        self._clear_pending()
        self.transcript.clear()
        self.prompt.clear()
        self._update_actions()

    def sync_project(self):
        """Also called after manual edits to the live project."""
        if self._baseline is not None and self._window.project != self._baseline:
            self._epoch += 1
            self.stop()
            self._clear_pending()
            self._say("提示", "工程已改变，旧草稿和上下文已清除。下一条消息将使用当前工程。")
        self._update_actions()

    def _sync_card(self):
        changes = self._result.changeset if self._result else None
        preview = changes is not None and changes.has_changes
        self.card.setVisible(preview)
        self.diff.setPlainText(changes.render_text() if preview else "")
        gpios = set()
        if preview:
            old, new = self._baseline.pins, self._draft.pins
            gpios = {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
            self.card_title.setText(
                ("待应用 · " + ("蓝色虚线标出引脚改动" if gpios else "配置变更"))
                if self._result.can_apply else "暂不可应用 · 请继续调整草稿"
            )
        self.preview_pins.emit(gpios)

    def _update_actions(self):
        settings = resolve_settings(self._settings)
        ready = _configured(settings)
        project = self._window.project is not None
        loading = self.busy
        self.provider_label.setToolTip(backend_label(settings))
        self.provider_label.setText(PROVIDERS[settings.provider].label
                                    if settings.provider in PROVIDERS else settings.provider)
        self.guide.setVisible(not ready or not project)
        self.guide.setText("先打开或新建一个工程。" if not project else
                           "打开「AI 设置」选择模型。可使用本地 Ollama、已登录的 CLI，或填写服务商 API Key。")
        self.prompt.setEnabled(ready and project)
        self.send_button.setEnabled(ready and project and not loading and bool(self.prompt.toPlainText().strip()))
        self.stop_button.setVisible(loading)
        self.stop_button.setEnabled(loading and not self._job.cancel.is_set())
        self.settings_button.setEnabled(not loading)
        self.apply_button.setEnabled(bool(self._result and self._result.can_apply and not loading))
        self.discard_button.setEnabled(not loading)
        self.undo_button.setVisible(self._window.can_undo_ai_changes())
        self.undo_button.setEnabled(not loading)
        self.progress.setText(("正在停止…" if self._job.cancel.is_set() else "正在处理草稿…")
                              if loading else "")

    @Slot()
    def send(self):
        if self.busy:
            return
        p = self._window.project
        settings = resolve_settings(self._settings)
        prompt = self.prompt.toPlainText().strip()
        if p is None or not _configured(settings) or not prompt:
            return
        self.sync_project()
        if self._conversation_backend is not None and self._conversation_backend != settings:
            # Environment overrides can change the destination independently of the settings dialog.
            self.reset_project()
            self.prompt.setPlainText(prompt)
            self._say("提示", "模型服务已变更，之前的对话和草稿不会发送给新服务。")
        if (not self._window.confirm_ai_privacy(settings)
                or self._window.project is not p or self.busy):
            return
        self._conversation_backend = settings
        if self._baseline is None:
            self._baseline = p.model_copy(deep=True)
        baseline = self._baseline.model_copy(deep=True)
        draft = self._draft.model_copy(deep=True) if self._draft is not None else None
        history, runner = self._history, self._runner
        self._job = TaskThread(lambda stop: runner(settings, baseline, draft, prompt, history, stop), self)
        self._job_epoch = self._epoch
        self._job.finished.connect(self._finished)
        self._say("你", prompt)
        self.prompt.clear()
        self._update_actions()
        self._job.start()

    @Slot()
    def stop(self):
        if self._job is not None:
            self._job.cancel.set()
            self._update_actions()

    @Slot()
    def _finished(self):
        job, epoch = self._job, self._job_epoch
        self._job = None
        job.deleteLater()
        if epoch == self._epoch:
            if self._window.project != self._baseline:
                self.sync_project()
            elif job.cancel.is_set() or getattr(job.result, "status", "") == "cancelled":
                self._say("提示", "本轮已停止，未应用任何修改。")
            elif job.error:
                self._say("提示", job.error)
            elif job.result:
                result = job.result
                self._say("AI", result.reply)
                self._result, self._draft, self._history = result, result.draft, result.history
                self._sync_card()
        self._update_actions()
        self.idle.emit()

    @Slot()
    def discard(self):
        if not self.busy:
            self._clear_pending()
            self._say("提示", "已放弃草稿，工程保持原样。")
            self._update_actions()

    @Slot()
    def apply(self):
        if self.busy or not self._result or not self._result.can_apply:
            return
        if self._window.project != self._baseline:
            self.sync_project()
            return
        draft, baseline = self._draft, self._baseline
        self._clear_pending()
        if self._window.apply_ai_changes(draft, expected=baseline):
            self._say("提示", "已应用到当前工程，尚未写入磁盘。")
        else:
            self._say("提示", "未应用：草稿已过期或涉及受保护字段。当前工程未改变。")
        self._update_actions()
