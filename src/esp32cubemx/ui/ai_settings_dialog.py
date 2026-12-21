"""Desktop configuration of hosted models, local Ollama or authenticated CLIs."""
import os
import shutil
from urllib.parse import urlsplit

from PySide6.QtCore import Slot, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
    QLineEdit, QPushButton, QVBoxLayout,
)

from ..ai.providers import CLI_PROVIDERS, PROVIDERS
from ..ai.settings import AISettings, load_settings, resolve_settings, save_settings
from .ai_assistant_panel import TaskThread, _configured


def _connection_test(settings, cancel):
    if settings.provider in CLI_PROVIDERS:
        from ..ai.cli_backends import check_cli
        check_cli(settings.provider)
        return "已确认命令和所需参数可用，未登录账号或发送工程。"
    from ..ai.llm_client import OpenAICompatibleClient
    OpenAICompatibleClient(settings).complete(
        [{"role": "user", "content": "仅回复 OK。"}], cancel=cancel,
    )
    return "已收到模型回复，没有发送任何工程数据。"


class AISettingsDialog(QDialog):
    def __init__(self, settings, store, parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 设置")
        self.setMinimumWidth(440)
        self._initial = self.selected = settings
        self._store = store
        self._job = self._deferred_done = None
        self._probe = _connection_test
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.provider = QComboBox()
        for preset in PROVIDERS.values():
            self.provider.addItem(preset.label, preset.id)
        self.provider.addItem("Gemini CLI（使用本机登录）", "gemini-cli")
        self.provider.addItem("Codex CLI（使用本机登录）", "codex-cli")
        form.addRow("模型服务", self.provider)
        self.endpoint = QLineEdit()
        self.model = QLineEdit()
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.remember = QCheckBox("在这台电脑上记住 Key（明文保存）")
        form.addRow("Base URL", self.endpoint)
        form.addRow("模型名称", self.model)
        form.addRow("API Key", self.key)
        form.addRow("", self.remember)
        layout.addLayout(form)
        self.cli_status = QLabel("本机 PATH：" + "；".join(
            f"{name} {'已找到' if shutil.which(name) else '未找到'}" for name in ("gemini", "codex")
        ))
        self.cli_status.setWordWrap(True)
        layout.addWidget(self.cli_status)
        self.env_hint = QLabel()
        self.env_hint.setWordWrap(True)
        layout.addWidget(self.env_hint)
        self.help = QLabel()
        self.help.setWordWrap(True)
        layout.addWidget(self.help)
        self.test_button = QPushButton("测试连接")
        self.test_button.clicked.connect(self.test_connection)
        layout.addWidget(self.test_button)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self._save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.endpoint.textEdited.connect(self._endpoint_edited)
        self.provider.setCurrentIndex(self.provider.findData(settings.provider))
        self.provider.currentIndexChanged.connect(self._fill)
        self._fill()

    def _fill(self):
        name = self.provider.currentData()
        try:
            stored = load_settings(self._store, provider=name, environ={})
        except (TypeError, ValueError):
            stored = AISettings(provider=name)
        values = self._initial if self._initial.provider == name else stored
        self._timeout = values.timeout
        self.endpoint.setText(values.base_url)
        self.model.setText(values.model)
        self.key.setText(values.api_key)
        self.remember.setChecked(bool(stored.api_key))
        cli = name in CLI_PROVIDERS
        for widget in (self.endpoint, self.model, self.key, self.remember):
            widget.setEnabled(not cli)
        active_env = [s for s in ("BASE_URL", "MODEL", "KEY") if "ESP32CUBEMX_AI_" + s in os.environ]
        self.env_hint.setText("环境变量覆盖以下设置：" + "、".join(active_env)
                              if active_env and not cli else "")
        self.env_hint.setVisible(bool(active_env) and not cli)
        self.help.setText("CLI 使用自己的认证；测试仅检查本机命令，不发送提示词。"
                          if cli else "Key 默认仅本次会话使用。测试会向所选模型发送一条短消息，可能计入额度。")
        self.status.clear()

    def _endpoint_edited(self):
        # An existing provider secret must never silently follow a manually edited URL.
        self.key.clear()
        self.remember.setChecked(False)

    def _values(self):
        return AISettings(provider=self.provider.currentData(), base_url=self.endpoint.text().strip(),
                          model=self.model.text().strip(), api_key=self.key.text().strip(),
                          timeout=self._timeout)

    @Slot()
    def test_connection(self):
        if self._job:
            return
        settings = resolve_settings(self._values())
        if not _configured(settings):
            self.status.setText("请先补全接口地址、模型和此服务需要的 Key。")
            return
        if settings.provider not in CLI_PROVIDERS:
            try:
                host = urlsplit(settings.base_url).hostname or "所选服务"
            except ValueError:
                self.status.setText("接口地址无效。")
                return
            self.status.setText(f"正在测试 {host}…")
        else:
            self.status.setText("正在检查本机 CLI…")
        probe = self._probe
        self.provider.setEnabled(False)
        for widget in (self.endpoint, self.model, self.key, self.remember, self.test_button):
            widget.setEnabled(False)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self._job = TaskThread(lambda stop: probe(settings, stop), self)
        self._job.finished.connect(self._probe_finished)
        self._job.start()

    @Slot()
    def _probe_finished(self):
        job = self._job
        self._job = None
        job.deleteLater()
        if self._deferred_done is not None:
            super().done(self._deferred_done)
            return
        self.provider.setEnabled(True)
        self.test_button.setEnabled(True)
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(True)
        for widget in (self.endpoint, self.model, self.key, self.remember):
            widget.setEnabled(self.provider.currentData() not in CLI_PROVIDERS)
        self.status.setText(job.error or job.result or "测试已停止。")

    def _save(self):
        if not self._job:
            form = self._values()
            save_settings(form, self._store, remember_key=self.remember.isChecked())
            self.selected = form  # Does not contain any values injected by the environment.
            self.accept()

    def done(self, code):
        if self._job is not None:
            self._deferred_done = code
            self._job.cancel.set()
            self.status.setText("正在停止测试…")
            return
        super().done(code)
