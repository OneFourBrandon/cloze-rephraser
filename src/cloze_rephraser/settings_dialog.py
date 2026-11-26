"""Settings dialog. The API key field works like Anki Explainer's: masked
input, the saved key is never shown (only its last four characters), and an
empty field keeps the saved key."""

from __future__ import annotations

from typing import Any

from aqt import mw
from aqt.qt import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QKeySequence,
    QKeySequenceEdit,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from aqt.utils import openLink, tooltip

from .openrouter import KEYS_URL, ApiError, OpenRouterClient, describe_key_info
from .secrets import mask


class SettingsDialog(QDialog):
    def __init__(self, rephraser: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.r = rephraser
        self.setWindowTitle("Cloze Rephraser")
        self.setMinimumWidth(520)
        cfg = rephraser.config
        layout = QVBoxLayout(self)

        self.enabled = QCheckBox("Rephrase cloze cards during review")
        self.enabled.setChecked(cfg["enabled"])
        layout.addWidget(self.enabled)

        form = QFormLayout()
        layout.addLayout(form)

        # -- API key
        saved = rephraser.secrets.get()
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText(f"Saved: {mask(saved)}" if saved else "sk-or-v1-…")
        show = QCheckBox("Show")
        show.toggled.connect(
            lambda on: self.key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        row = QHBoxLayout()
        row.addWidget(self.key_edit, 1)
        row.addWidget(show)
        form.addRow("OpenRouter API key", row)

        buttons = QHBoxLayout()
        test = QPushButton("Test connection")
        test.clicked.connect(self._test)
        get_key = QPushButton("Get a key…")
        get_key.clicked.connect(lambda: openLink(KEYS_URL))
        remove = QPushButton("Remove saved key")
        remove.clicked.connect(self._remove_key)
        for b in (test, get_key, remove):
            buttons.addWidget(b)
        buttons.addStretch(1)
        form.addRow("", buttons)
        self.key_status = QLabel("")
        self.key_status.setWordWrap(True)
        form.addRow("", self.key_status)

        # -- model
        self.model = QLineEdit(cfg["model"])
        reset_model = QPushButton("Default")
        reset_model.clicked.connect(lambda: self.model.setText(rephraser.defaults["model"]))
        row = QHBoxLayout()
        row.addWidget(self.model, 1)
        row.addWidget(reset_model)
        form.addRow("Model ID", row)

        # -- behaviour
        self.first_original = QCheckBox("Show the original the first time a card is seen")
        self.first_original.setChecked(cfg["original_on_first_review"])
        form.addRow("", self.first_original)

        self.check = QCheckBox("Check each rewording for grammar and meaning (one extra call)")
        self.check.setChecked(cfg["check_rewording"])
        form.addRow("", self.check)

        self.math = QCheckBox("Give calculation cards new numbers (changes the hidden answers too)")
        self.math.setChecked(cfg["vary_math_numbers"])
        form.addRow("", self.math)

        self.max_alternates = QSpinBox()
        self.max_alternates.setRange(1, 50)
        self.max_alternates.setValue(cfg["max_alternates"])
        self.max_alternates.setToolTip(
            "Alternates are generated one per review until a note has this many.\n"
            "After that no more are generated and one is picked at random."
        )
        form.addRow("Alternates stored per note", self.max_alternates)

        self.prefetch = QSpinBox()
        self.prefetch.setRange(0, 30)
        self.prefetch.setValue(cfg["prefetch_cards"])
        self.prefetch.setToolTip("How many upcoming cards get an alternate generated ahead of time.")
        form.addRow("Cards prepared ahead", self.prefetch)

        self.shortcut = QKeySequenceEdit(QKeySequence(cfg["show_original_shortcut"]))
        form.addRow("Show original text shortcut", self.shortcut)

        self.button = QCheckBox('Show a "Base card" button at the bottom left of the review screen')
        self.button.setChecked(cfg["show_original_button"])
        form.addRow("", self.button)

        self.link = QCheckBox('Show a small "show original" link under rephrased cards')
        self.link.setChecked(cfg["show_original_link"])
        form.addRow("", self.link)

        # -- cache / status
        row = QHBoxLayout()
        clear = QPushButton("Delete stored alternates")
        clear.clicked.connect(self._clear_cache)
        row.addWidget(clear)
        row.addStretch(1)
        form.addRow("Storage", row)
        self.status = QLabel(rephraser.status_text())
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def _test(self) -> None:
        key = self.key_edit.text().strip() or self.r.secrets.get() or ""
        if not key:
            self.key_status.setText("Enter an API key first.")
            return
        self.key_status.setText("Testing…")
        base = self.r.config["api_base"]

        def work() -> str:
            return describe_key_info(OpenRouterClient(key, base_url=base).key_info())

        def done(future: Any) -> None:
            try:
                self.key_status.setText("✓ Connected.\n" + future.result())
            except ApiError as e:
                self.key_status.setText("✗ " + e.message)
            except Exception as e:
                self.key_status.setText(f"✗ {type(e).__name__}")

        mw.taskman.run_in_background(work, done)

    def _remove_key(self) -> None:
        self.r.secrets.remove()
        self.key_edit.clear()
        self.key_edit.setPlaceholderText("sk-or-v1-…")
        self.key_status.setText("Saved key removed.")

    def _clear_cache(self) -> None:
        if self.r.cache is not None:
            self.r.cache.clear()
        self.r.pins.clear()
        self.status.setText(self.r.status_text())
        tooltip("Stored alternates deleted.", parent=self)

    def accept(self) -> None:
        new_key = self.key_edit.text().strip()
        if new_key:
            self.r.secrets.set(new_key)
        config = dict(self.r.config)
        config.update(
            enabled=self.enabled.isChecked(),
            model=self.model.text().strip(),
            original_on_first_review=self.first_original.isChecked(),
            check_rewording=self.check.isChecked(),
            vary_math_numbers=self.math.isChecked(),
            max_alternates=self.max_alternates.value(),
            prefetch_cards=self.prefetch.value(),
            show_original_shortcut=self.shortcut.keySequence().toString(),
            show_original_button=self.button.isChecked(),
            show_original_link=self.link.isChecked(),
        )
        self.r.save_config(config)
        super().accept()
