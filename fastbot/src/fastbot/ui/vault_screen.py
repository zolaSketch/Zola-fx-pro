"""Vault screen (Step 5): add / edit / delete encrypted entries.

Two layers:

- ``VaultScreenController`` — pure-Python logic over :class:`Vault`
  (unlock/create, entries metadata, save/delete, idle auto-lock). Fully
  unit-testable without a display.
- ``VaultScreen`` — the PySide6 widget. Qt is imported lazily/guarded so
  importing this module never breaks headless engine use; on a desktop
  with PySide6 installed the widget is the real screen. Stored secret
  values are never shown back in the form (selecting an entry fills only
  key/kind; leaving the value blank on save keeps the existing value).
"""
from __future__ import annotations

from pathlib import Path

from fastbot.vault.vault import ENTRY_KINDS, Vault, unlock_vault_at_start

try:  # Qt is optional at import time (headless/CI may lack libGL).
    from PySide6.QtCore import QTimer, Signal
    from PySide6.QtWidgets import (
        QComboBox,
        QFileDialog,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QListWidget,
        QPushButton,
        QSpinBox,
        QVBoxLayout,
        QWidget,
    )

    _QT_AVAILABLE = True
except Exception:  # pragma: no cover - exercised on desktops with Qt libs
    _QT_AVAILABLE = False


class VaultScreenController:
    """All vault-screen behaviour, with no UI dependencies."""

    def __init__(self, vault_path: str | Path, idle_timeout_s: float | None = 300.0) -> None:
        self.vault_path = Path(vault_path)
        self.idle_timeout_s = idle_timeout_s
        self.vault: Vault | None = None

    @property
    def exists(self) -> bool:
        return self.vault_path.is_file()

    @property
    def is_locked(self) -> bool:
        return self.vault is None or self.vault.is_locked

    def unlock(self, master_password: str) -> None:
        self.vault = unlock_vault_at_start(
            self.vault_path, master_password, idle_timeout_s=self.idle_timeout_s
        )

    def lock(self) -> None:
        if self.vault is not None:
            self.vault.lock()

    def check_idle(self) -> bool:
        """True if this call auto-locked the vault (idle timeout hit)."""
        if self.vault is None:
            return False
        return self.vault.check_idle()

    def set_idle_timeout_minutes(self, minutes: float) -> None:
        self.idle_timeout_s = (minutes * 60.0) if minutes and minutes > 0 else None
        if self.vault is not None:
            self.vault.idle_timeout_s = self.idle_timeout_s

    def entries_metadata(self) -> list[dict]:
        """[{key, kind, filename}] — never values."""
        if self.vault is None:
            raise RuntimeError("vault not unlocked")
        return self.vault.list_entries()

    def save_entry(
        self,
        key: str,
        kind: str,
        value: str | None = None,
        photo_path: str | Path | None = None,
    ) -> None:
        if self.vault is None:
            raise RuntimeError("vault not unlocked")
        if kind == "photo":
            if photo_path is None:
                raise ValueError("choose a photo file for a photo entry")
            self.vault.add_photo_file(key, photo_path)
            return
        if value:
            self.vault.set_entry(key, kind, value=value)
        elif key in self.vault.keys():
            # Blank value on edit = keep the stored secret untouched.
            self.vault.set_entry(key, kind, value=self.vault.get_text(key))
        else:
            self.vault.set_entry(key, kind, value=value or "")

    def delete_entry(self, key: str) -> None:
        if self.vault is None:
            raise RuntimeError("vault not unlocked")
        self.vault.delete(key)


if _QT_AVAILABLE:  # pragma: no cover - needs a desktop Qt/libGL (see tests)

    class VaultScreen(QWidget):
        """Desktop vault screen: unlock once, manage entries, auto-lock."""

        unlocked = Signal()
        locked = Signal()

        def __init__(self, controller: VaultScreenController, parent=None) -> None:
            super().__init__(parent)
            self.controller = controller
            self._photo_path: str | None = None
            self._entry_keys: list[str] = []

            layout = QVBoxLayout(self)
            layout.addWidget(QLabel("FASTBOT Vault — encrypted personal data"))

            pw_row = QHBoxLayout()
            self.password_edit = QLineEdit()
            self.password_edit.setEchoMode(QLineEdit.Password)
            self.password_edit.setPlaceholderText("Master password")
            self.unlock_button = QPushButton(
                "Unlock" if controller.exists else "Create vault & unlock"
            )
            self.lock_button = QPushButton("Lock now")
            pw_row.addWidget(self.password_edit)
            pw_row.addWidget(self.unlock_button)
            pw_row.addWidget(self.lock_button)
            layout.addLayout(pw_row)

            self.status_label = QLabel("Locked")
            layout.addWidget(self.status_label)

            self.entries_list = QListWidget()
            layout.addWidget(self.entries_list)

            self.key_edit = QLineEdit()
            self.key_edit.setPlaceholderText("Key, e.g. email_main")
            self.kind_combo = QComboBox()
            self.kind_combo.addItems(list(ENTRY_KINDS))
            self.value_edit = QLineEdit()
            self.value_edit.setPlaceholderText("Value (never shown back after saving)")
            layout.addWidget(self.key_edit)
            layout.addWidget(self.kind_combo)
            layout.addWidget(self.value_edit)

            photo_row = QHBoxLayout()
            self.photo_label = QLabel("No photo selected")
            self.browse_button = QPushButton("Choose ID photo…")
            photo_row.addWidget(self.photo_label)
            photo_row.addWidget(self.browse_button)
            layout.addLayout(photo_row)

            idle_row = QHBoxLayout()
            idle_row.addWidget(QLabel("Auto-lock after idle minutes (0 = never):"))
            self.idle_spin = QSpinBox()
            self.idle_spin.setRange(0, 1440)
            self.idle_spin.setValue(int((controller.idle_timeout_s or 0) // 60))
            idle_row.addWidget(self.idle_spin)
            layout.addLayout(idle_row)

            buttons = QHBoxLayout()
            self.save_button = QPushButton("Add / save entry")
            self.delete_button = QPushButton("Delete selected entry")
            buttons.addWidget(self.save_button)
            buttons.addWidget(self.delete_button)
            layout.addLayout(buttons)

            self.unlock_button.clicked.connect(self._on_unlock)
            self.lock_button.clicked.connect(self.lock)
            self.save_button.clicked.connect(self._on_save)
            self.delete_button.clicked.connect(self._on_delete)
            self.browse_button.clicked.connect(self._on_browse)
            self.entries_list.currentRowChanged.connect(self._on_select)
            self.kind_combo.currentTextChanged.connect(self._on_kind_changed)
            self.idle_spin.valueChanged.connect(
                lambda minutes: self.controller.set_idle_timeout_minutes(minutes)
            )

            self._idle_timer = QTimer(self)
            self._idle_timer.setInterval(1000)
            self._idle_timer.timeout.connect(self._on_timer)
            self._idle_timer.start()

            self._on_kind_changed(self.kind_combo.currentText())
            self._set_unlocked_ui(False)

        # -- internals -------------------------------------------------------

        def _set_unlocked_ui(self, unlocked: bool) -> None:
            for widget in (
                self.entries_list,
                self.key_edit,
                self.kind_combo,
                self.value_edit,
                self.browse_button,
                self.save_button,
                self.delete_button,
                self.idle_spin,
                self.lock_button,
            ):
                widget.setEnabled(unlocked)
            self.password_edit.setEnabled(not unlocked)
            self.unlock_button.setEnabled(not unlocked)

        def _on_timer(self) -> None:
            if self.controller.check_idle():
                self.lock()
                self.status_label.setText("Vault auto-locked after idle time")

        def _on_unlock(self) -> None:
            try:
                self.controller.unlock(self.password_edit.text())
            except Exception as exc:  # VaultError family — messages carry no secrets
                self.status_label.setText(str(exc))
                return
            self.password_edit.clear()
            self.status_label.setText("Unlocked")
            self._set_unlocked_ui(True)
            self.refresh_entries()
            self.unlocked.emit()

        def lock(self) -> None:
            self.controller.lock()
            self.value_edit.clear()
            self.key_edit.clear()
            self._photo_path = None
            self.photo_label.setText("No photo selected")
            self._set_unlocked_ui(False)
            self.status_label.setText("Locked")
            self.locked.emit()

        def refresh_entries(self) -> None:
            self.entries_list.clear()
            self._entry_keys = []
            if self.controller.is_locked:
                return
            for meta in self.controller.entries_metadata():
                self._entry_keys.append(meta["key"])
                suffix = f" ({meta['filename']})" if meta.get("filename") else ""
                self.entries_list.addItem(f"{meta['key']} — {meta['kind']}{suffix}")

        def _on_select(self, row: int) -> None:
            if row < 0 or row >= len(self._entry_keys):
                return
            meta = self.controller.entries_metadata()[row]
            self.key_edit.setText(meta["key"])
            index = self.kind_combo.findText(meta["kind"])
            if index >= 0:
                self.kind_combo.setCurrentIndex(index)
            self.value_edit.clear()  # stored secrets are never displayed

        def _on_kind_changed(self, kind: str) -> None:
            self.value_edit.setEchoMode(
                QLineEdit.Password if kind == "password" else QLineEdit.Normal
            )

        def _on_browse(self) -> None:
            path, _ = QFileDialog.getOpenFileName(
                self, "Choose ID photo", "", "Images (*.png *.jpg *.jpeg)"
            )
            if path:
                self._photo_path = path
                self.photo_label.setText(Path(path).name)

        def _on_save(self) -> None:
            try:
                self.controller.save_entry(
                    self.key_edit.text().strip(),
                    self.kind_combo.currentText(),
                    value=self.value_edit.text() or None,
                    photo_path=self._photo_path,
                )
            except Exception as exc:
                self.status_label.setText(str(exc))
                return
            self.value_edit.clear()
            self._photo_path = None
            self.photo_label.setText("No photo selected")
            self.status_label.setText("Entry saved")
            self.refresh_entries()

        def _on_delete(self) -> None:
            row = self.entries_list.currentRow()
            if row < 0 or row >= len(self._entry_keys):
                return
            self.controller.delete_entry(self._entry_keys[row])
            self.key_edit.clear()
            self.value_edit.clear()
            self.status_label.setText("Entry deleted")
            self.refresh_entries()

else:  # headless fallback: widget unavailable, controller still fully usable
    VaultScreen = None  # type: ignore[assignment]


__all__ = ["VaultScreenController", "VaultScreen"]
