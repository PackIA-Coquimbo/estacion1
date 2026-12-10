"""OS-held lock: a crashed owner releases it without deleting a successor's file."""
import os
import errno
from pathlib import Path


class ChannelLock:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.fstat(self.fd).st_size == 0:
                os.write(self.fd, b'\0')
            os.lseek(self.fd, 0, os.SEEK_SET)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.lseek(self.fd, 1, os.SEEK_SET)
            owner = str(os.getpid()).encode('ascii')
            os.write(self.fd, owner)
            os.ftruncate(self.fd, 1+len(owner))
        except OSError as exc:
            os.close(self.fd)
            self.fd = None
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise FileExistsError(f'Canal ocupado: {self.path}') from None
            raise

    def close(self):
        if self.fd is not None:
            # Closing releases the native lock on both platforms. Keep the inode.
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
