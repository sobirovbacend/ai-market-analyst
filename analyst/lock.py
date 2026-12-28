"""Cross-process file locks (released by the OS even if the process dies)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import IO, Optional


class FileLock:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._handle: Optional[IO[bytes]] = None

    def acquire(self) -> bool:
        """Try to take the lock without waiting."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is None:
            return
        if os.name == "nt":
            import msvcrt

            self._handle.seek(0)
            msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
        self._handle.close()
        self._handle = None
