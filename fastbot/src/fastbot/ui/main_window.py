"""FASTBOT desktop window (Step 6): dark, modern, and strictly read-only
toward the engine.

Layout:
- **Tasks** tab: link + instruction + Start; live cards per task (current
  step, elapsed seconds, model calls, cost); a RED waiting area for tasks
  that need the user, each with a big "Jump to browser window" button and
  a Resume button.
- **Vault** tab: the Step-5 ``VaultScreen`` embedded.
- **Settings** tab: AI provider choice, API keys, local model path,
  parallel task count, speed mode, phone-push service.

A 250 ms ``QTimer`` calls ``AppController.poll()`` — the widget code only
renders the returned snapshot. It never awaits engine work, so the
interface cannot slow the tasks (the controller records its own tick
cost, shown in the header, as the smoothness proof).
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from fastbot.ui.app_controller import (
    AppController,
    SettingsStore,
    TaskCardState,
    apply_settings_view,
    settings_to_view,
)

DARK_QSS = """
QWidget { background: #101319; color: #e6e9f0; font-size: 13px; }
QMainWindow::separator { background: #232936; }
QTabWidget::pane { border: none; }
QTabBar::tab { background: #171b24; color: #9aa3b2; padding: 8px 18px; border: none; }
QTabBar::tab:selected { background: #1f2531; color: #ffffff; border-bottom: 2px solid #4f7cff; }
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {
    background: #171b24; border: 1px solid #2a3140; border-radius: 6px;
    padding: 6px 8px; color: #e6e9f0;
}
QPushButton {
    background: #27324a; color: #ffffff; border: 1px solid #35456a;
    border-radius: 6px; padding: 7px 14px;
}
QPushButton:hover { background: #314064; }
QPushButton#startButton { background: #2e6b34; border-color: #3f8a47; font-weight: bold; }
QPushButton#focusButton { background: #b3122e; border-color: #ff3355; font-size: 15px; font-weight: bold; padding: 12px 20px; }
QPushButton#focusButton:hover { background: #d11638; }
QFrame#waitingArea { background: #2a0d14; border: 2px solid #ff3355; border-radius: 10px; }
QFrame#taskCard { background: #171b24; border: 1px solid #2a3140; border-radius: 10px; }
QFrame#taskCard[waiting="true"] { border: 2px solid #ff3355; background: #221218; }
QFrame#taskCard[done="true"] { border-color: #2e6b34; }
QLabel#stepLabel { color: #8fb3ff; font-weight: bold; }
QLabel#waitingTitle { color: #ff6680; font-size: 16px; font-weight: bold; }
QScrollArea { border: none; }
QListWidget { background: #171b24; border: 1px solid #2a3140; border-radius: 8px; }
"""

try:  # Qt optional at import time (headless CI/sandbox may lack libGL).
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtWidgets import (
        QComboBox,
        QDoubleSpinBox,
        QFileDialog,
        QFormLayout,
        QFrame,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QPushButton,
        QScrollArea,
        QSpinBox,
        QTabWidget,
        QVBoxLayout,
        QWidget,
    )

    from fastbot.config import Settings
    from fastbot.ui.vault_screen import VaultScreen, VaultScreenController

    _QT_AVAILABLE = True
except Exception:  # pragma: no cover - exercised on real desktops
    _QT_AVAILABLE = False


if _QT_AVAILABLE:  # pragma: no cover - needs desktop Qt/libGL (see tests)

    def _short(text: str, limit: int = 64) -> str:
        return text if len(text) <= limit else text[: limit - 1] + "…"

    class TaskCard(QWidget):
        """One live task card; updated in place from snapshots."""

        def __init__(self, state: TaskCardState, on_outcome=None) -> None:
            super().__init__()
            self.task_id = state.task_id
            self.setObjectName("taskCard")
            layout = QVBoxLayout(self)
            self.title_label = QLabel(_short(state.url))
            self.title_label.setStyleSheet("font-weight: bold;")
            self.instruction_label = QLabel(_short(state.instruction, 90))
            self.instruction_label.setWordWrap(True)
            self.step_label = QLabel("")
            self.step_label.setObjectName("stepLabel")
            self.meta_label = QLabel("")
            outcome_row = QHBoxLayout()
            self.accept_button = QPushButton("✓ Accept")
            self.reject_button = QPushButton("✗ Reject")
            if on_outcome is not None:
                self.accept_button.clicked.connect(
                    lambda _c=False, tid=state.task_id: on_outcome(tid, True))
                self.reject_button.clicked.connect(
                    lambda _c=False, tid=state.task_id: on_outcome(tid, False))
            outcome_row.addWidget(self.accept_button)
            outcome_row.addWidget(self.reject_button)
            outcome_row.addStretch(1)
            self.outcome_row = outcome_row
            layout.addWidget(self.title_label)
            layout.addWidget(self.instruction_label)
            layout.addWidget(self.step_label)
            layout.addWidget(self.meta_label)
            layout.addLayout(outcome_row)
            self.update_state(state)

        def update_state(self, s: TaskCardState) -> None:
            self.step_label.setText(f"{s.status} · {s.current_step}")
            cache = f" · cache: {s.cache_outcome}" if s.cache_outcome else ""
            quality = f" · quality: {s.quality_verdict}" if s.quality_verdict else ""
            pay = f" · pay ${s.pay_usd:.4f}" if s.pay_usd else ""
            self.meta_label.setText(
                f"⏱ {s.elapsed_s:.1f}s · model calls: {s.model_calls} · "
                f"cost: ${s.cost_usd:.4f}{cache}{quality}{pay}"
            )
            finished = s.status in {"done", "failed"}
            self.accept_button.setVisible(finished)
            self.reject_button.setVisible(finished)
            if s.waiting:
                self.step_label.setText(
                    f"🔴 Waiting for you ({s.waiting_s:.0f}s) — {s.pause_reason}"
                )
            elif s.error:
                self.step_label.setText(f"⚠️ {s.current_step}: {_short(s.error, 80)}")
            self.setProperty("waiting", s.waiting)
            self.setProperty("done", s.status == "done")
            self.style().unpolish(self)
            self.style().polish(self)

    class MainWindow(QWidget):
        def __init__(
            self,
            controller: AppController,
            settings_store: SettingsStore,
            settings: Settings,
            vault_controller: VaultScreenController | None = None,
            on_vault_unlocked: Callable[[], None] | None = None,
            parent=None,
        ) -> None:
            super().__init__(parent)
            self.controller = controller
            self.store = settings_store
            self.settings = settings
            self.vault_controller = vault_controller
            self._cards: dict[str, TaskCard] = {}
            self._waiting_ids: tuple[str, ...] = ()

            self.setWindowTitle("FASTBOT")
            self.resize(1180, 760)
            self.setStyleSheet(DARK_QSS)

            root = QVBoxLayout(self)
            header = QHBoxLayout()
            title = QLabel("⚡ FASTBOT")
            title.setStyleSheet("font-size: 20px; font-weight: bold;")
            self.stats_label = QLabel("engine: starting…")
            header.addWidget(title)
            header.addStretch(1)
            header.addWidget(self.stats_label)
            root.addLayout(header)

            self.tabs = QTabWidget()
            self.tabs.addTab(self._build_tasks_tab(), "Tasks")
            self.tabs.addTab(self._build_vault_tab(), "Vault")
            self.tabs.addTab(self._build_settings_tab(), "Settings")
            root.addWidget(self.tabs)

            self._timer = QTimer(self)
            self._timer.setInterval(250)
            self._timer.timeout.connect(self._refresh)
            self._timer.start()
            self._refresh()

        # -- Tasks tab ---------------------------------------------------------

        def _build_tasks_tab(self) -> QWidget:
            tab = QWidget()
            layout = QVBoxLayout(tab)

            form = QHBoxLayout()
            self.url_edit = QLineEdit()
            self.url_edit.setPlaceholderText("Paste task link…  https://example.com/form")
            self.instruction_edit = QLineEdit()
            self.instruction_edit.setPlaceholderText(
                "Instruction…  Fill Email with vault:email_main, then click Submit"
            )
            self.start_button = QPushButton("▶ Start task")
            self.start_button.setObjectName("startButton")
            form.addWidget(self.url_edit, 2)
            form.addWidget(self.instruction_edit, 3)
            form.addWidget(self.start_button)
            layout.addLayout(form)

            self.waiting_area = QFrame()
            self.waiting_area.setObjectName("waitingArea")
            waiting_layout = QVBoxLayout(self.waiting_area)
            waiting_layout.addWidget(QLabel("🔴 Needs you — other tasks keep running"))
            self.waiting_area.setVisible(False)
            layout.addWidget(self.waiting_area)

            self.profit_label = QLabel("")
            self.profit_label.setWordWrap(True)
            layout.addWidget(self.profit_label)

            self.recovered_area = QFrame()
            self.recovered_area.setObjectName("waitingArea")
            recovered_layout = QVBoxLayout(self.recovered_area)
            recovered_layout.addWidget(QLabel("♻️ Recovered after interruption — resume where it stopped"))
            self.recovered_area.setVisible(False)
            layout.addWidget(self.recovered_area)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            cards_host = QWidget()
            self.cards_layout = QVBoxLayout(cards_host)
            self.cards_layout.addStretch(1)
            scroll.setWidget(cards_host)
            layout.addWidget(scroll, 1)

            self.start_button.clicked.connect(self._on_start)
            return tab

        def _on_outcome(self, task_id: str, accepted: bool) -> None:
            result = self.controller.record_quality_outcome(task_id, accepted)
            if result.get("auto_paused"):
                self.stats_label.setText("⛔ Task type auto-paused: rejection rate above your limit")
            self._refresh()

        def _on_start(self) -> None:
            try:
                self.controller.submit_task(self.url_edit.text(), self.instruction_edit.text())
            except ValueError as exc:
                self.stats_label.setText(str(exc))
                return
            self.instruction_edit.clear()
            self._refresh()

        # -- Vault tab -----------------------------------------------------------

        def _build_vault_tab(self) -> QWidget:
            if VaultScreen is None or self.vault_controller is None:
                tab = QWidget()
                QVBoxLayout(tab).addWidget(
                    QLabel("Vault screen unavailable (PySide6 widgets not importable).")
                )
                return tab
            return VaultScreen(self.vault_controller)

        # -- Settings tab ----------------------------------------------------------

        def _build_settings_tab(self) -> QWidget:
            tab = QWidget()
            layout = QVBoxLayout(tab)
            form = QFormLayout()
            view = settings_to_view(self.settings)

            self.provider_combo = QComboBox()
            self.provider_combo.addItems(["local", "browseruse", "local_model"])
            self.provider_combo.setCurrentText(view["model_provider"])
            form.addRow("AI provider (local / cloud / local model)", self.provider_combo)

            self.model_edit = QLineEdit(view["model_name"])
            form.addRow("Model name", self.model_edit)

            path_row = QHBoxLayout()
            self.local_path_edit = QLineEdit(view["local_model_path"])
            self.local_path_edit.setPlaceholderText("Path to locally downloaded model")
            browse = QPushButton("Browse…")
            browse.clicked.connect(self._on_browse_local_model)
            path_row.addWidget(self.local_path_edit, 1)
            path_row.addWidget(browse)
            form.addRow("Local model path", path_row)

            self.api_keys_edit = QLineEdit()
            self.api_keys_edit.setEchoMode(QLineEdit.Password)
            self.api_keys_edit.setPlaceholderText(
                "Saved in vault ✓" if view["api_key_set"] else "API key(s), comma-separated"
            )
            form.addRow("API keys (vault only)", self.api_keys_edit)

            self.cheap_edit = QLineEdit(view["cheap_model"])
            form.addRow("Cheap/fast model", self.cheap_edit)
            self.smart_edit = QLineEdit(view["smart_model"])
            form.addRow("Smart model", self.smart_edit)

            self.parallel_spin = QSpinBox()
            self.parallel_spin.setRange(1, 10)
            self.parallel_spin.setValue(int(view["max_concurrent"]))
            form.addRow("Parallel tasks", self.parallel_spin)

            self.speed_combo = QComboBox()
            self.speed_combo.addItems(["turbo", "balanced", "quality"])
            self.speed_combo.setCurrentText(view["speed_mode"])
            form.addRow("Speed mode", self.speed_combo)

            self.headless_combo = QComboBox()
            self.headless_combo.addItems(["headed (visible browser)", "headless"])
            self.headless_combo.setCurrentIndex(0 if not view["headless"] else 1)
            form.addRow("Browser window", self.headless_combo)

            self.cost_spin = QDoubleSpinBox()
            self.cost_spin.setRange(0.0, 10.0)
            self.cost_spin.setDecimals(4)
            self.cost_spin.setSingleStep(0.0005)
            self.cost_spin.setValue(float(view["cost_per_model_call_usd"]))
            form.addRow("Est. cost per model call ($)", self.cost_spin)

            self.push_combo = QComboBox()
            self.push_combo.addItems(["none", "ntfy", "telegram"])
            self.push_combo.setCurrentText(view["push_provider"])
            form.addRow("Phone notifications (free)", self.push_combo)

            self.ntfy_server_edit = QLineEdit(view["push_ntfy_server"])
            form.addRow("ntfy server", self.ntfy_server_edit)
            self.ntfy_topic_edit = QLineEdit()
            self.ntfy_topic_edit.setEchoMode(QLineEdit.Password)
            self.ntfy_topic_edit.setPlaceholderText(
                "Saved in vault ✓" if view["ntfy_topic_set"] else "Secret ntfy topic"
            )
            form.addRow("ntfy topic (vault only)", self.ntfy_topic_edit)

            self.telegram_chat_edit = QLineEdit(view["push_telegram_chat_id"])
            form.addRow("Telegram chat id", self.telegram_chat_edit)
            self.telegram_token_edit = QLineEdit()
            self.telegram_token_edit.setEchoMode(QLineEdit.Password)
            self.telegram_token_edit.setPlaceholderText(
                "Saved in vault ✓" if view["telegram_token_set"] else "Telegram bot token"
            )
            form.addRow("Telegram bot token (vault only)", self.telegram_token_edit)

            self.default_pay_spin = QDoubleSpinBox()
            self.default_pay_spin.setRange(0.0, 100.0)
            self.default_pay_spin.setDecimals(4)
            self.default_pay_spin.setSingleStep(0.001)
            self.default_pay_spin.setValue(float(view.get("default_pay_per_task_usd") or 0.005))
            form.addRow("Default pay per task ($)", self.default_pay_spin)

            self.quality_combo = QComboBox()
            self.quality_combo.addItems(["on (recommended)", "off"])
            self.quality_combo.setCurrentIndex(0 if view.get("quality_enabled", True) else 1)
            form.addRow("Quality layer", self.quality_combo)

            self.reject_spin = QDoubleSpinBox()
            self.reject_spin.setRange(0.0, 1.0)
            self.reject_spin.setDecimals(2)
            self.reject_spin.setSingleStep(0.05)
            self.reject_spin.setValue(float(view.get("quality_max_rejection_rate") or 0.3))
            form.addRow("Pause type if rejection rate > (0–1)", self.reject_spin)

            self.quality_secs_spin = QDoubleSpinBox()
            self.quality_secs_spin.setRange(0.5, 30.0)
            self.quality_secs_spin.setDecimals(1)
            self.quality_secs_spin.setValue(float(view.get("quality_max_seconds") or 3.0))
            form.addRow("Quality check max added seconds", self.quality_secs_spin)

            def _toggle(label, key):
                combo = QComboBox()
                combo.addItems(["on", "off"])
                combo.setCurrentIndex(0 if view.get(key, True) else 1)
                form.addRow(label, combo)
                return combo

            self.healing_combo = _toggle("Self-healing", "self_healing_enabled")
            self.learning_combo = _toggle("Learning memory", "learning_memory_enabled")
            self.speculative_combo = _toggle("Speculative execution", "speculative_execution_enabled")
            self.smart_wait_combo = _toggle("Smart wait (no fixed sleeps)", "smart_wait_enabled")
            self.fallback_combo = _toggle("Local model fallback", "local_fallback_enabled")
            self.crash_combo = _toggle("Crash recovery checkpoints", "crash_recovery_enabled")
            self.profit_combo = _toggle("Profit meter recording", "profit_enabled")

            # Step 9 Gmail (read-only): wait bound + optional push topic.
            self.gmail_wait_spin = QSpinBox()
            self.gmail_wait_spin.setRange(5, 600)
            self.gmail_wait_spin.setSuffix(" s")
            self.gmail_wait_spin.setValue(int(view.get("gmail_code_wait_timeout_s") or 90))
            form.addRow("Wait for code/link email", self.gmail_wait_spin)
            self.gmail_topic_edit = QLineEdit(view.get("gmail_push_topic") or "")
            self.gmail_topic_edit.setPlaceholderText("projects/<proj>/topics/<topic> (optional)")
            form.addRow("Gmail push topic", self.gmail_topic_edit)

            layout.addLayout(form)
            self.gmail_status_label = QLabel("Gmail (read-only): …")
            self.gmail_status_label.setWordWrap(True)
            layout.addWidget(self.gmail_status_label)
            gmail_buttons = QHBoxLayout()
            _connect_btn = QPushButton("Connect Gmail (read-only)")
            _connect_btn.clicked.connect(lambda _c=False: self.controller.connect_gmail())
            _disconnect_btn = QPushButton("Disconnect Gmail")
            _disconnect_btn.clicked.connect(lambda _c=False: self.controller.disconnect_gmail())
            gmail_buttons.addWidget(_connect_btn)
            gmail_buttons.addWidget(_disconnect_btn)
            layout.addLayout(gmail_buttons)
            self.settings_status = QLabel("")
            self.settings_status.setWordWrap(True)
            layout.addWidget(self.settings_status)
            save = QPushButton("Save settings")
            save.clicked.connect(self._on_save_settings)
            layout.addWidget(save)
            layout.addStretch(1)
            return tab

        def _on_browse_local_model(self) -> None:
            path, _ = QFileDialog.getOpenFileName(self, "Local model file", "", "All files (*)")
            if path:
                self.local_path_edit.setText(path)

        def _on_save_settings(self) -> None:
            view = {
                "model_provider": self.provider_combo.currentText(),
                "model_name": self.model_edit.text().strip(),
                "cheap_model": self.cheap_edit.text().strip(),
                "smart_model": self.smart_edit.text().strip(),
                "local_model_path": self.local_path_edit.text().strip(),
                "max_concurrent": self.parallel_spin.value(),
                "speed_mode": self.speed_combo.currentText(),
                "headless": self.headless_combo.currentIndex() == 1,
                "cost_per_model_call_usd": self.cost_spin.value(),
                "push_provider": self.push_combo.currentText(),
                "push_ntfy_server": self.ntfy_server_edit.text().strip() or "https://ntfy.sh",
                "push_telegram_chat_id": self.telegram_chat_edit.text().strip(),
                "default_pay_per_task_usd": self.default_pay_spin.value(),
                "quality_enabled": self.quality_combo.currentIndex() == 0,
                "quality_max_rejection_rate": self.reject_spin.value(),
                "quality_max_seconds": self.quality_secs_spin.value(),
                "self_healing_enabled": self.healing_combo.currentIndex() == 0,
                "learning_memory_enabled": self.learning_combo.currentIndex() == 0,
                "speculative_execution_enabled": self.speculative_combo.currentIndex() == 0,
                "smart_wait_enabled": self.smart_wait_combo.currentIndex() == 0,
                "local_fallback_enabled": self.fallback_combo.currentIndex() == 0,
                "crash_recovery_enabled": self.crash_combo.currentIndex() == 0,
                "profit_enabled": self.profit_combo.currentIndex() == 0,
                "gmail_enabled": True,
                "gmail_code_wait_timeout_s": self.gmail_wait_spin.value(),
                "gmail_push_topic": self.gmail_topic_edit.text().strip() or None,
            }
            secrets = {
                "api_keys": self.api_keys_edit.text().strip() or None,
                "ntfy_topic": self.ntfy_topic_edit.text().strip() or None,
                "telegram_bot_token": self.telegram_token_edit.text().strip() or None,
            }
            apply_settings_view(self.settings, view, secrets)
            vault = (
                self.vault_controller.vault
                if self.vault_controller and not self.vault_controller.is_locked
                else None
            )
            warnings = self.store.save(self.settings, secrets, vault=vault)
            self.controller.bridge.apply_settings(self.settings)
            self.api_keys_edit.clear()
            self.ntfy_topic_edit.clear()
            self.telegram_token_edit.clear()
            self.settings_status.setText("; ".join(warnings) or "Saved. Secrets live in the vault only.")

        # -- refresh (the 250 ms tick: render snapshot, nothing else) ---------------

        def _refresh(self) -> None:
            snapshot = self.controller.poll()
            perf = snapshot.perf
            tick = perf["ui_tick"]
            self.stats_label.setText(
                f"engine: {snapshot.stats.get('engine', '?')} · "
                f"UI tick p95 {tick['p95_ms']}ms (max {tick['max_ms']}ms) · "
                f"alerts fired: {perf['alerts_fired']}"
            )
            self._refresh_waiting(snapshot.waiting_cards)
            self._refresh_step7(snapshot.stats)
            self._refresh_recovered(snapshot.stats.get("recovered") or [])
            _gm = snapshot.stats.get("gmail") or {}
            if getattr(self, "gmail_status_label", None) is not None:
                if _gm.get("connected"):
                    _text = f"connected as {_gm.get('email') or 'your account'}"
                elif _gm.get("error"):
                    _text = f"error: {_gm['error']}"
                else:
                    _text = "not connected"
                self.gmail_status_label.setText(f"Gmail (read-only): {_text}")
            seen: set[str] = set()
            for state in snapshot.cards:
                seen.add(state.task_id)
                card = self._cards.get(state.task_id)
                if card is None:
                    card = TaskCard(state, on_outcome=self._on_outcome)
                    self._cards[state.task_id] = card
                    self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
                else:
                    card.update_state(state)
            for task_id in list(self._cards):
                if task_id not in seen:
                    self._cards.pop(task_id).deleteLater()

        def _refresh_step7(self, stats: dict) -> None:
            profit = stats.get("profit") or {}
            report = stats.get("daily_report") or {}
            totals = profit.get("totals") or {}
            quality = (stats.get("quality") or {}).get("global") or {}
            losing = profit.get("losing_types") or []
            lines = []
            if totals:
                lines.append(
                    f"💰 Profit/hour (accepted work): ${totals.get('profit_per_hour_usd', 0)}/h · "
                    f"profit ${totals.get('profit', 0)} · AI spend ${totals.get('ai_cost', 0)}"
                )
            if quality.get("score") is not None:
                lines.append(
                    f"🎯 Quality score: {quality['score']:.0%} "
                    f"({quality.get('accepted', 0)} accepted / {quality.get('rejected', 0)} rejected)"
                )
            if report:
                lines.append(
                    f"📅 Today: {report.get('finished', 0)} finished · {report.get('failed', 0)} failed · "
                    f"{report.get('waiting_for_user', 0)} waited · avg {report.get('avg_speed_s', 0)}s · "
                    f"AI ${report.get('ai_spend_usd', 0)}"
                )
            if losing:
                lines.append(f"⚠️ Losing money: {len(losing)} task type(s) — see Settings/profit panel to stop")
            self.profit_label.setText("\n".join(lines))

        def _refresh_recovered(self, recovered: list) -> None:
            ids = tuple(r.get("task_id", "") for r in recovered)
            if ids == getattr(self, "_recovered_ids", ()):
                return
            self._recovered_ids = ids
            layout = self.recovered_area.layout()
            while layout.count() > 1:
                item = layout.takeAt(1)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            self.recovered_area.setVisible(bool(recovered))
            for entry in recovered:
                row = QWidget()
                row_layout = QHBoxLayout(row)
                info = QLabel(f"{_short(entry.get('url', ''))} — {_short(entry.get('instruction', ''), 60)}")
                info.setWordWrap(True)
                resume_button = QPushButton("♻️ Resume where it stopped")
                tid = entry.get("task_id", "")
                resume_button.clicked.connect(
                    lambda _c=False, t=tid: (self.controller.resume_recovered(t), self._refresh()))
                row_layout.addWidget(info, 1)
                row_layout.addWidget(resume_button)
                layout.addWidget(row)

        def _refresh_waiting(self, waiting: list[TaskCardState]) -> None:
            ids = tuple(c.task_id for c in waiting)
            if ids == self._waiting_ids:
                return  # don't rebuild buttons under the user's cursor
            self._waiting_ids = ids
            layout = self.waiting_area.layout()
            while layout.count() > 1:  # keep the title row (index 0)
                item = layout.takeAt(1)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            self.waiting_area.setVisible(bool(waiting))
            for state in waiting:
                row = QWidget()
                row_layout = QHBoxLayout(row)
                _info_text = (
                    f"{state.pause_reason}: {_short(state.pause_detail, 70)}\n"
                    f"{_short(state.url)} · waiting {state.waiting_s:.0f}s"
                )
                if getattr(state, "draft_reply", ""):
                    _info_text += (
                        "\n✉️ Draft reply (edit + send it yourself — "
                        "FASTBOT never sends):\n" + _short(state.draft_reply, 400)
                    )
                info = QLabel(_info_text)
                info.setWordWrap(True)
                focus_button = QPushButton("🎯 Jump to browser window")
                focus_button.setObjectName("focusButton")
                focus_button.clicked.connect(
                    lambda _checked=False, tid=state.task_id: self.controller.focus_task(tid)
                )
                resume_button = QPushButton("✓ I've finished — resume")
                resume_button.clicked.connect(
                    lambda _checked=False, tid=state.task_id: self.controller.resume_task(tid)
                )
                row_layout.addWidget(info, 1)
                row_layout.addWidget(focus_button)
                row_layout.addWidget(resume_button)
                layout.addWidget(row)
            self.tabs.setTabText(0, f"Tasks ({len(waiting)} need you)" if waiting else "Tasks")

        def closeEvent(self, event) -> None:  # noqa: N802 (Qt naming)
            import threading

            threading.Thread(target=self.controller.shutdown, daemon=True).start()
            super().closeEvent(event)

else:  # headless fallback (sandbox/CI without Qt/OpenGL)
    MainWindow = None  # type: ignore[assignment]


__all__ = ["MainWindow", "DARK_QSS"]
