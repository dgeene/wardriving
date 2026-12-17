"""Private original-file storage and a cross-process single-importer lock.

The hobby/local MVP targets POSIX (flock). No uploaded filename is a path.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import tempfile


class ImportProblem(Exception):
    def __init__(self, code, message, session_id=None):
        super().__init__(message)
        self.code = code
        self.session_id = session_id


@contextmanager
def importer_lock(engine):
    database = engine.url.database
    if not database or database == ':memory:':
        raise ImportProblem('database', 'Imports require a file-backed SQLite database')
    path = Path(database).resolve()
    fd = os.open(path.with_name(path.name + '.import.lock'),
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ImportProblem('busy', 'Another import or maintenance operation is active') from None
        yield
    finally:
        os.close(fd)  # releases flock even on exceptions


class SourceStorage:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_mode & 0o077:
            raise ImportProblem('storage', 'Source storage must be a private, nonsymlink directory (mode 0700)')
        for name in ('tmp', 'sources'):
            path = self.root / name
            path.mkdir(mode=0o700, exist_ok=True)
            if path.is_symlink() or path.stat().st_mode & 0o077:
                raise ImportProblem('storage', 'Source subdirectories must be private nonsymlink directories')

    @contextmanager
    def stage(self, stream, max_bytes):
        fd, filename = tempfile.mkstemp(dir=self.root / 'tmp', prefix='upload-')
        path = Path(filename)
        digest = hashlib.sha256()
        size = 0
        try:
            with os.fdopen(fd, 'wb') as target:
                while chunk := stream.read(min(65536, max_bytes - size + 1)):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ImportProblem('too_large', 'Source exceeds the configured byte limit')
                    target.write(chunk)
                    digest.update(chunk)
                target.flush()
                os.fsync(target.fileno())
            yield path, digest.hexdigest(), size
        finally:
            path.unlink(missing_ok=True)

    def retain(self, staged, digest):
        key = 'sources/' + digest
        target = self.root / key
        try:
            os.link(staged, target)  # exclusive creation; never overwrite or follow a symlink
        except FileExistsError:
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, 'rb') as existing:
                if hashlib.file_digest(existing, 'sha256').hexdigest() != digest:
                    raise ImportProblem('storage', 'Retained source failed its integrity check')
        return key

    def cleanup(self, referenced_keys):
        """Caller holds the importer lock. Only remove known generated names."""
        removed = 0
        for path in (self.root / 'tmp').glob('upload-*'):
            if path.is_file() and not path.is_symlink():
                path.unlink()
                removed += 1
        for path in (self.root / 'sources').iterdir():
            if (len(path.name) == 64 and all(c in '0123456789abcdef' for c in path.name)
                    and 'sources/' + path.name not in referenced_keys
                    and path.is_file() and not path.is_symlink()):
                path.unlink()
                removed += 1
        return removed
