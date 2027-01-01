"""Resumable uploads, so a shaky phone connection doesn't mean starting over.

The page's script asks for an upload id, sends each picked file in small
pieces (each piece names its file and where in the file it starts), retries
any piece that drops, and then posts the normal form with the upload id
instead of the files. Sending a piece again is harmless: it overwrites the
same bytes. A piece that starts past what the server has is refused with the
size the server does have, so the page can carry on from there.

The same rules as a one-shot upload apply: safe paths only (no '..',
absolute paths or drive letters), a cap on total bytes and on file count,
and each upload in its own folder under <data_dir>/uploads/<id>/, which
becomes the job's vault/ (or upload.zip) when the form is posted. Unfinished
uploads are dropped after an hour without a new piece, and all of them on a
restart (the bookkeeping is in memory; the app runs as one process).
"""

import secrets
import shutil
import threading
import time
from pathlib import Path

from webapp.safezip import UploadError, _member_path, remove

ID_LEN = 32  # hex chars
IDLE_SECONDS = 3600
DONE_SECONDS = 3600   # how long a posted upload remembers its job (for a repeated post)
MAX_OPEN = 20         # unfinished uploads at once


class UploadGone(UploadError):
    """The upload id is unknown or expired; the page starts a new one."""


class PieceOutOfOrder(UploadError):
    def __init__(self, have: int):
        super().__init__(f"The server has {have} bytes of that file.")
        self.have = have


class UploadStore:
    def __init__(self, root: Path, *, max_bytes: int, max_files: int):
        self.root = Path(root)
        remove(self.root)   # uploads from before a restart can't resume
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.max_files = max_files
        self._open: dict = {}   # id -> {"files": {rel: size}, "touched": t}
        self._done: dict = {}   # id -> (job id, time)
        self._lock = threading.Lock()
        threading.Thread(target=self._janitor, daemon=True).start()

    @staticmethod
    def valid_id(upload_id) -> bool:
        return (isinstance(upload_id, str) and len(upload_id) == ID_LEN
                and all(c in "0123456789abcdef" for c in upload_id))

    def start(self) -> str:
        with self._lock:
            self._sweep()
            if len(self._open) >= MAX_OPEN:
                raise UploadError("The converter is busy right now. Try again in a few minutes.")
            upload_id = secrets.token_hex(ID_LEN // 2)
            (self.root / upload_id).mkdir()
            self._open[upload_id] = {"files": {}, "touched": time.time()}
        return upload_id

    def put(self, upload_id: str, path: str, offset: int, data: bytes) -> int:
        """Write one piece; returns how many bytes of that file the server now has."""
        rel = _member_path(path or "")
        if not rel.parts:
            raise UploadError("A piece arrived without a file name.")
        base = (self.root / upload_id).resolve() if self.valid_id(upload_id) else None
        with self._lock:
            up = self._open.get(upload_id) if base else None
            if up is None:
                raise UploadGone("That upload has expired. Start again.")
            target = (base / rel).resolve()
            if not target.is_relative_to(base) or target == base:
                raise UploadError(f"The folder contains an unsafe path ({path!r}).")
            key = rel.as_posix()
            have = up["files"].get(key)
            if have is None and len(up["files"]) >= self.max_files:
                raise UploadError(f"The folder has more than {self.max_files} files.")
            if offset < 0 or offset > (have or 0):
                raise PieceOutOfOrder(have or 0)
            new_size = max(have or 0, offset + len(data))
            total = sum(up["files"].values()) - (have or 0) + new_size
            if total > self.max_bytes:
                raise UploadError(f"The vault is larger than {self.max_bytes // 2**20} MB.")
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "r+b" if target.is_file() else "wb") as out:
                out.seek(offset)
                out.write(data)
            up["files"][key] = new_size
            up["touched"] = time.time()
            return new_size

    def job_for(self, upload_id: str):
        """The job an already-posted upload started, so a repeated post
        (its first answer lost on the way back) doesn't start a second one."""
        with self._lock:
            done = self._done.get(upload_id)
            return done[0] if done else None

    def claim(self, upload_id: str, dest: Path, as_zip: bool = False) -> None:
        """Move the upload into a job folder: as dest (the vault folder), or,
        for a zip sent in pieces, its single file as dest."""
        with self._lock:
            up = self._open.pop(upload_id, None) if self.valid_id(upload_id) else None
        if up is None:
            raise UploadGone("That upload has expired. Pick your files and try again.")
        src = self.root / upload_id
        try:
            if as_zip:
                files = [f for f in src.rglob("*") if f.is_file()]
                if len(files) != 1 or not files[0].name.lower().endswith(".zip"):
                    raise UploadError("Upload your vault as a .zip file, or pick the vault folder.")
                shutil.move(files[0], dest)
            else:
                if not up["files"]:
                    raise UploadError("No files arrived. Pick your folder and try again.")
                shutil.move(src, dest)
        finally:
            remove(src)

    def finished(self, upload_id: str, job_id: str) -> None:
        with self._lock:
            self._done[upload_id] = (job_id, time.time())

    def _janitor(self) -> None:
        while True:
            time.sleep(60)
            with self._lock:
                self._sweep()

    def _sweep(self) -> None:
        now = time.time()
        for uid, up in list(self._open.items()):
            if now - up["touched"] > IDLE_SECONDS:
                del self._open[uid]
                remove(self.root / uid)
        for uid, (_, t) in list(self._done.items()):
            if now - t > DONE_SECONDS:
                del self._done[uid]
