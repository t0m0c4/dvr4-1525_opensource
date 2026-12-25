"""Background QThread helpers so DVR network I/O never blocks the Qt UI."""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import QObject, QThread, Signal


class FunctionWorker(QThread):
    """Run an arbitrary callable in a background thread and emit result or error."""

    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable[[], Any], parent: Optional[QObject] = None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:
            self.failed.emit(str(exc))
        else:
            self.succeeded.emit(result)


class WorkerManager(QObject):
    """Tracks live FunctionWorker threads so they aren't GC'd mid-run."""

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self._workers: set[QThread] = set()

    def run(
        self,
        fn: Callable[[], Any],
        on_success: Optional[Callable[[Any], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_finished: Optional[Callable[[], None]] = None,
    ) -> FunctionWorker:
        worker = FunctionWorker(fn, self)
        self._workers.add(worker)

        if on_success is not None:
            worker.succeeded.connect(on_success)
        if on_error is not None:
            worker.failed.connect(on_error)

        def _cleanup() -> None:
            self._workers.discard(worker)
            if on_finished is not None:
                on_finished()
            worker.deleteLater()

        worker.finished.connect(_cleanup)
        worker.start()
        return worker

    def wait_all(self, timeout_ms: int = 2000) -> None:
        for w in list(self._workers):
            w.wait(timeout_ms)
