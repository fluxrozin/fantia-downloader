"""出力ディレクトリのプロセス排他ロック。"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from types import TracebackType

logger = logging.getLogger(__name__)

LOCK_FILENAME = ".fantia-downloader.lock"


class OutputLockError(RuntimeError):
    """同一出力先を別プロセスが使用中。"""


class OutputLock:
    """出力ルート単位の非ブロッキング排他ロック。"""

    def __init__(self, output_dir: Path) -> None:
        self._output_dir = output_dir
        self._path = output_dir / LOCK_FILENAME
        self._fh: object | None = None

    def __enter__(self) -> OutputLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()

    def acquire(self) -> None:
        self._output_dir.mkdir(parents=True, exist_ok=True)
        fh = self._path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                try:
                    fh.seek(0)
                    if fh.read(1) == b"":
                        fh.write(b"0")
                        fh.flush()
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    fh.close()
                    raise OutputLockError(
                        f"出力先が他プロセスで使用中である: {self._output_dir}"
                    ) from exc
            else:
                import fcntl

                try:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    fh.close()
                    raise OutputLockError(
                        f"出力先が他プロセスで使用中である: {self._output_dir}"
                    ) from exc
        except Exception:
            if not isinstance(sys.exc_info()[1], OutputLockError):
                fh.close()
            raise
        self._fh = fh
        logger.debug("出力ロックを取得した: %s", self._path)

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            logger.debug("出力ロック解除に失敗した: %s", self._path)
        try:
            fh.close()
        except OSError:
            pass
