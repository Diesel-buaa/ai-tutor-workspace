from __future__ import annotations

import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

SUPPORTED_INBOX_EXTENSIONS = {".json", ".txt", ".md", ".csv", ".html", ".htm"}


class _InboxEventHandler(FileSystemEventHandler):
    def __init__(self, callback: Callable[[Path], None]) -> None:
        super().__init__()
        self._callback = callback

    def on_created(self, event: FileSystemEvent) -> None:
        if event.is_directory:
            return
        path = Path(str(event.src_path))
        if path.suffix.lower() in SUPPORTED_INBOX_EXTENSIONS and not path.name.startswith("."):
            # 等待外部进程（如 WorkBuddy）完成文件写入与句柄释放
            time.sleep(0.5)
            self._callback(path)


class InboxWatcher:
    """
    本地 data/inbox/ 目录热监听器：
    同时兼容：
      1. 通道 A：WorkBuddy 定时任务自动导出的 .json / .md 群聊文件
      2. 应急备用轨：个人微信 ex-skill 兼容导出文件 (.txt / .csv / .html / .json)
    """

    def __init__(
        self,
        inbox_dir: Path,
        processed_dir: Optional[Path] = None,
        on_file_ready: Optional[Callable[[Path], None]] = None,
    ) -> None:
        self.inbox_dir = inbox_dir
        self.processed_dir = processed_dir or (inbox_dir / "processed")
        self.inbox_dir.mkdir(parents=True, exist_ok=True)
        self.processed_dir.mkdir(parents=True, exist_ok=True)
        self.on_file_ready = on_file_ready
        self._observer: Optional[Observer] = None

    def scan_existing(self) -> list[Path]:
        """扫描启动前已积压在 inbox 中的待处理文件"""
        pending: list[Path] = []
        for item in sorted(self.inbox_dir.iterdir()):
            if item.is_file() and item.suffix.lower() in SUPPORTED_INBOX_EXTENSIONS and not item.name.startswith("."):
                pending.append(item)
                if self.on_file_ready:
                    self.on_file_ready(item)
        return pending

    def archive_processed_file(self, file_path: Path) -> Path:
        """处理完成后移入 processed 子目录归档，避免重复触发"""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = self.processed_dir / f"{stamp}_{file_path.name}"
        shutil.move(str(file_path), str(dest))
        return dest

    def start_background(self) -> None:
        if self._observer is not None:
            return
        handler = _InboxEventHandler(self._handle_incoming)
        observer = Observer()
        observer.schedule(handler, str(self.inbox_dir), recursive=False)
        observer.daemon = True
        observer.start()
        self._observer = observer

    def stop(self) -> None:
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=3.0)
            self._observer = None

    def _handle_incoming(self, path: Path) -> None:
        if not path.exists():
            return
        if self.on_file_ready:
            self.on_file_ready(path)
