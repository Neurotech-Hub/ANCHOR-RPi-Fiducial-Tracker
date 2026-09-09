"""Session logging: CSV rows, JSONL events, JSON metadata (spec §23).

A background writer thread drains a bounded queue so disk stalls can never
block the tracking loop; overflow rows are dropped and counted.
"""

from __future__ import annotations

import csv
import json
import logging
import queue
import threading
from pathlib import Path

from .schemas import CSV_COLUMNS, utc_now_iso

log = logging.getLogger(__name__)

_SENTINEL = object()


class SessionLogger:
    def __init__(
        self,
        session_id: str,
        directory: str | Path,
        metadata: dict,
        queue_size: int = 2000,
        columns: list[str] | None = None,
    ):
        self.session_id = session_id
        self.directory = Path(directory) / session_id
        self.directory.mkdir(parents=True, exist_ok=True)
        self._metadata = metadata
        self._columns = columns if columns is not None else CSV_COLUMNS
        self._queue: queue.Queue = queue.Queue(maxsize=queue_size)
        self._dropped = 0
        self._written = 0
        self._closed = False
        self._error: str | None = None
        self._write_metadata()
        self._thread = threading.Thread(target=self._run, name="session-logger", daemon=True)
        self._thread.start()

    # -- producer side (tracking thread) ------------------------------------

    def log_row(self, row: dict) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(("row", row))
        except queue.Full:
            self._dropped += 1

    def log_event(self, event_type: str, data: dict | None = None) -> None:
        if self._closed:
            return
        event = {"utc_time": utc_now_iso(), "type": event_type}
        if data:
            event.update(data)
        try:
            self._queue.put_nowait(("event", event))
        except queue.Full:
            self._dropped += 1

    def set_baseline_quality(self, quality: dict) -> None:
        self._metadata["baseline_quality"] = quality

    @property
    def stats(self) -> dict:
        return {"rows_written": self._written, "rows_dropped": self._dropped, "error": self._error}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(_SENTINEL)
        self._thread.join(timeout=10)
        self._metadata["end_utc"] = utc_now_iso()
        self._metadata["rows_logged"] = self._written
        self._metadata["rows_dropped"] = self._dropped
        self._write_metadata()

    # -- writer thread -------------------------------------------------------

    def _write_metadata(self) -> None:
        try:
            with open(self.directory / "metadata.json", "w") as f:
                json.dump(self._metadata, f, indent=2, default=str)
        except OSError as e:
            self._error = f"metadata write failed: {e}"
            log.error("session %s: %s", self.session_id, self._error)

    def _run(self) -> None:
        csv_path = self.directory / "tracking.csv"
        events_path = self.directory / "events.jsonl"
        try:
            with open(csv_path, "w", newline="") as csv_file, open(events_path, "a") as events_file:
                writer = csv.DictWriter(csv_file, fieldnames=self._columns, extrasaction="ignore")
                writer.writeheader()
                while True:
                    item = self._queue.get()
                    if item is _SENTINEL:
                        break
                    kind, payload = item
                    if kind == "row":
                        writer.writerow(payload)
                        self._written += 1
                    else:
                        events_file.write(json.dumps(payload, default=str) + "\n")
                        events_file.flush()
        except OSError as e:
            self._error = f"log write failed: {e}"
            log.error("session %s: %s — logging disabled for this session", self.session_id, self._error)
            # Drain the queue so producers never block.
            while True:
                item = self._queue.get()
                if item is _SENTINEL:
                    break
