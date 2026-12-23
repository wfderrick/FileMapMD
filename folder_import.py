"""Preview and link a local folder selected through the desktop, never an HTTP path."""

from collections import Counter
from contextlib import contextmanager
from itertools import islice
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import threading

from catalog_folder import candidates, is_link, record_error
from library import AppError, Library, positive


def choose_folder() -> Path | None:
    # Each dialog owns its Tk event loop on the child process's main thread.
    try:
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve())], check=True, capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return Path(result.stdout.decode("utf-8")) if result.stdout else None
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        raise AppError("Cannot open the folder picker. Run FileMapMD on a desktop with "
                       "Python's Tk support installed, or use catalog_folder.py.", 503) from exc


class FolderImport:
    def __init__(self, db: Library):
        self.db = db
        self._lock = threading.Lock()
        self._pending: tuple[str, Path] | None = None

    @contextmanager
    def _exclusive(self):
        if not self._lock.acquire(blocking=False):
            raise AppError("A folder selection or import is already in progress.", 409)
        try:
            yield
        except OSError as exc:
            raise AppError("Cannot access that folder. Check its location and permissions.") from exc
        except sqlite3.Error as exc:
            raise AppError("Import interrupted. Check library storage and rescan the folder.", 500) from exc
        finally:
            self._lock.release()

    def _root(self, folder: Path) -> Path:
        if is_link(folder.lstat()) or not folder.is_dir():
            raise AppError("Select a folder that is not a symlink or junction.")
        root = folder.resolve(strict=True)
        if root.is_relative_to(self.db.data_dir):
            raise AppError("Select a folder outside the library data folder.")
        return root

    def preview(self) -> dict:
        with self._exclusive():
            self._pending = None
            folder = choose_folder()
            if not folder:
                return {"cancelled": True}
            root = self._root(Path(folder))
            report = self._scan(root, apply=False)
            token = secrets.token_urlsafe(32)
            self._pending = (token, root)
            return {**report, "token": token}

    def apply(self, token: str, property_id: int | None) -> dict:
        with self._exclusive():
            if not (self._pending and isinstance(token, str) and token.isascii()
                    and secrets.compare_digest(token, self._pending[0])):
                raise AppError("Preview the folder again before importing.", 409)
            _, root = self._pending
            self._pending = None
            if self._root(root) != root:
                raise AppError("The folder location changed. Preview it again.", 409)
            if property_id is not None:
                property_id = positive(property_id, "property")
                self.db.get_property(property_id)
            return self._scan(root, apply=True, property_id=property_id)

    def _scan(self, root, *, apply, property_id=None):
        counts = Counter(eligible=0, skipped=0, other=0, errors=0, created=0, updated=0, unchanged=0)
        sample = []
        files = candidates(root, self.db.data_dir, False, counts)
        while batch := list(islice(files, 100)):
            counts["eligible"] += len(batch)
            sample.extend(str(p.relative_to(root)) for p in batch[:5 - len(sample)])
            if apply:
                with self.db.catalog_batch() as link:
                    for path in batch:
                        try:
                            counts[link(path, property_id)] += 1
                        except (AppError, OSError) as exc:
                            record_error(path, exc, counts)
        return {"folder": str(root), "sample": sample, **counts}


if __name__ == "__main__":
    import tkinter as tk
    from tkinter.filedialog import askdirectory

    window = tk.Tk()
    window.withdraw()
    window.attributes("-topmost", True)
    selected = askdirectory(parent=window, title="Choose a project folder", mustexist=True)
    window.destroy()
    sys.stdout.buffer.write((selected or "").encode("utf-8"))
