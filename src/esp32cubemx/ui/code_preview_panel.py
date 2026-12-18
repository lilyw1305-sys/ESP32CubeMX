"""Read-only multi-file preview with syntax cues."""
from PySide6.QtCore import QRegularExpression, QSignalBlocker
from PySide6.QtGui import QColor, QFont, QFontDatabase, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout, QWidget

from esp32cubemx.core.contracts import CodeGenResult, ThemeMode


class _Highlight(QSyntaxHighlighter):
    def __init__(self, document):
        super().__init__(document)
        self.configure("", ThemeMode.DARK)

    def configure(self, path, theme):
        dark = theme is ThemeMode.DARK
        keywords = r"\b(?:if|else|for|while|return|int|char|void|const|static|struct|typedef|bool|true|false|unsigned|switch|case|sizeof)\b"
        if path.endswith("CMakeLists.txt") or path.endswith(".cmake"):
            keywords = r"\b(?:cmake_minimum_required|include|project|idf_component_register|SRCS|INCLUDE_DIRS|PRIV_REQUIRES|REQUIRES|set|if|endif)\b"
        elif path.endswith("Kconfig") or "sdkconfig" in path:
            keywords = r"\b(?:CONFIG_\w+|config|bool|default|depends|menu|endmenu|choice|endchoice)\b"
        comment = r"//.*$" if path.endswith((".c", ".h")) else r"#.*$"
        patterns = [
            (keywords, "#89b8ff", "#154b91", True),
            (r"^\s*#\s*\w+|\b[A-Z][A-Z0-9_]+\b", "#d2a3f3", "#74468b", False),
            (r'"(?:\\.|[^"\\])*"', "#eac585", "#905016", False),
            (comment, "#94a79c", "#466e52", False),
            (r"^.*USER CODE (?:BEGIN|END)\b.*$", "#84e1c2", "#06614d", True),
        ]
        self.rules = []
        for pattern, night, day, bold in patterns:
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(night if dark else day))
            if bold:
                fmt.setFontWeight(QFont.Weight.Bold)
            self.rules.append((QRegularExpression(pattern), fmt))
        self.rehighlight()

    def highlightBlock(self, text):
        for expression, style in self.rules:
            matches = expression.globalMatch(text)
            while matches.hasNext():
                match = matches.next()
                self.setFormat(match.capturedStart(), match.capturedLength(), style)


class CodePreviewPanel(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._result = CodeGenResult()
        self._theme = ThemeMode.DARK
        self.files = QComboBox()
        self.components = QLabel()
        self.components.setWordWrap(True)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.copy = QPushButton("复制当前文件")
        self.copy.clicked.connect(self._copy)
        self.editor = QPlainTextEdit()
        self.editor.setReadOnly(True)
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.editor.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self._highlighter = _Highlight(self.editor.document())
        self.files.currentIndexChanged.connect(self._show_file)
        row = QHBoxLayout()
        row.addWidget(self.files, 1)
        row.addWidget(self.copy)
        layout = QVBoxLayout(self)
        layout.addLayout(row)
        layout.addWidget(self.components)
        layout.addWidget(self.warning)
        layout.addWidget(self.editor)
        self.set_codegen_result(self._result)
        self.set_theme(self._theme)

    def set_codegen_result(self, result: CodeGenResult) -> None:
        self._result = result
        current = self.files.currentText()
        with QSignalBlocker(self.files):
            self.files.clear()
            self.files.addItems([f.rel_path for f in result.files])
            index = self.files.findText(current)
            if index >= 0:
                self.files.setCurrentIndex(index)
        self.components.setText("ESP-IDF v6.1 组件：" + (", ".join(result.required_idf_components) or "无"))
        self.warning.setText("\n".join(result.warnings))
        self.warning.setVisible(bool(result.warnings))
        self._show_file(self.files.currentIndex())

    def _show_file(self, index):
        file = self._result.files[index] if 0 <= index < len(self._result.files) else None
        content = file.content if file else ""
        if self.editor.toPlainText() != content:
            self.editor.setPlainText(content)
        self.copy.setEnabled(file is not None)
        self._highlighter.configure(file.rel_path if file else "", self._theme)

    def set_theme(self, mode: ThemeMode) -> None:
        self._theme = mode
        colors = "background:#161d2a;color:#e2eaf3" if mode is ThemeMode.DARK else "background:#fff;color:#202a35"
        self.editor.setStyleSheet(f"QPlainTextEdit {{{colors};}}")
        self._highlighter.configure(self.files.currentText(), mode)

    def _copy(self):
        from PySide6.QtWidgets import QApplication

        index = self.files.currentIndex()
        if index >= 0:
            QApplication.clipboard().setText(self._result.files[index].content)
