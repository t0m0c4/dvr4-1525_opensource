"""System Exception Alarms configuration tab (from qt_alarms)."""

from __future__ import annotations

from typing import Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..config import DvrConfig
from ..dvr_client import (
    SYSTEM_ALARM_METHODS,
    SYSTEM_ALARMS,
    DvrClient,
    NotificationItem,
    TriggerConfig,
)
from .workers import WorkerManager


class SystemAlarmsTab(QWidget):
    """Configure beep, monitor alarm, email, center, and FTP for DVR system exceptions."""

    status_message = Signal(str, bool)

    def __init__(self, config: DvrConfig, parent=None):
        super().__init__(parent)
        self._config = config
        self._workers = WorkerManager(self)
        self._loaded_once = False
        self._triggers: Dict[str, TriggerConfig] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(QLabel("Configure actions for DVR system exception alarms:", self))
        top.addStretch(1)

        self.reload_btn = QPushButton("Reload", self)
        self.reload_btn.clicked.connect(self.load_system_alarms)
        top.addWidget(self.reload_btn)

        self.save_btn = QPushButton("Apply System Alarms", self)
        self.save_btn.setProperty("role", "primary")
        self.save_btn.clicked.connect(self.save_system_alarms)
        top.addWidget(self.save_btn)
        root.addLayout(top)

        headers = ["Alarm Event"] + [label for _m, label in SYSTEM_ALARM_METHODS]
        self.table = QTableWidget(len(SYSTEM_ALARMS), len(headers), self)
        self.table.setHorizontalHeaderLabels(headers)
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for c in range(1, len(headers)):
            self.table.horizontalHeader().setSectionResizeMode(
                c, QHeaderView.ResizeMode.ResizeToContents
            )

        for r, (alarm_id, alarm_label) in enumerate(SYSTEM_ALARMS):
            self.table.setItem(r, 0, QTableWidgetItem(f"{alarm_label} ({alarm_id})"))
            for c in range(1, len(headers)):
                item = QTableWidgetItem()
                item.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
                )
                item.setCheckState(Qt.CheckState.Unchecked)
                self.table.setItem(r, c, item)

        root.addWidget(self.table, 1)

    def update_config(self, config: DvrConfig) -> None:
        self._config = config
        if self._loaded_once:
            self.load_system_alarms()

    def on_tab_activated(self) -> None:
        if not self._loaded_once:
            self._loaded_once = True
            self.load_system_alarms()

    def load_system_alarms(self) -> None:
        self.reload_btn.setEnabled(False)
        self.status_message.emit("Loading system alarm triggers...", False)

        def _fetch():
            client = DvrClient(self._config)
            loaded: Dict[str, TriggerConfig] = {}
            errors: List[str] = []
            for alarm_id, _ in SYSTEM_ALARMS:
                try:
                    loaded[alarm_id] = client.get_trigger(alarm_id)
                except Exception as exc:
                    errors.append(f"{alarm_id}: {exc}")
            if not loaded and errors:
                raise RuntimeError(errors[0])
            return loaded, errors

        def _done(result):
            loaded, errors = result
            self._triggers = loaded
            for r, (alarm_id, _) in enumerate(SYSTEM_ALARMS):
                cfg = loaded.get(alarm_id)
                if cfg is None:
                    continue
                for idx, (method, _label) in enumerate(SYSTEM_ALARM_METHODS):
                    item = self.table.item(r, idx + 1)
                    if item is not None:
                        item.setCheckState(
                            Qt.CheckState.Checked
                            if cfg.has_method(method)
                            else Qt.CheckState.Unchecked
                        )
            if errors:
                self.status_message.emit(
                    f"Loaded {len(loaded)}/{len(SYSTEM_ALARMS)} system alarms ({len(errors)} skipped)",
                    False,
                )
            else:
                self.status_message.emit("Loaded all system alarms", False)

        def _err(msg: str):
            self.status_message.emit(f"Failed to load system alarms: {msg}", True)

        self._workers.run(
            _fetch,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.reload_btn.setEnabled(True),
        )

    def save_system_alarms(self) -> None:
        method_keys = [m for m, _ in SYSTEM_ALARM_METHODS]
        method_set = set(method_keys)
        queue: List[TriggerConfig] = []

        for r, (alarm_id, _) in enumerate(SYSTEM_ALARMS):
            prev = self._triggers.get(alarm_id)
            event_type = prev.event_type if (prev and prev.event_type) else alarm_id
            kept = [
                n
                for n in (prev.notifications if prev else [])
                if n.method not in method_set
            ]
            for idx, method in enumerate(method_keys):
                item = self.table.item(r, idx + 1)
                if item is not None and item.checkState() == Qt.CheckState.Checked:
                    kept.append(NotificationItem(id=method, method=method))

            queue.append(
                TriggerConfig(
                    id=alarm_id,
                    event_type=event_type,
                    video_input_channel_id=0,
                    notifications=kept,
                )
            )

        self.save_btn.setEnabled(False)
        self.status_message.emit("Saving system alarms...", False)

        def _save():
            client = DvrClient(self._config)
            for cfg in queue:
                client.put_trigger(cfg)
            return queue

        def _done(saved: List[TriggerConfig]):
            for cfg in saved:
                self._triggers[cfg.id] = cfg
            self.status_message.emit("Saved all system alarm settings.", False)

        def _err(msg: str):
            self.status_message.emit(f"Error saving system alarms: {msg}", True)
            QMessageBox.warning(self, "Save Error", f"Failed to save system alarms:\n{msg}")

        self._workers.run(
            _save,
            on_success=_done,
            on_error=_err,
            on_finished=lambda: self.save_btn.setEnabled(True),
        )
