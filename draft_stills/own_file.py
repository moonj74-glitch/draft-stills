"""One file made here, from its first byte to its name. Only that file is ever named or removed, never another one that
took its place meanwhile (found by GPT on January 1, 2027). The same module is used in Draft Stills and the bridges."""
from __future__ import annotations

import os
import secrets
from pathlib import Path


def _look(path):
    try:
        return os.lstat(path)
    except OSError:
        return None


def is_file_at(path, known) -> bool:
    there = _look(path)
    return there is not None and os.path.samestat(there, known)


def remove_known(place: Path, known) -> None:
    """Remove one file made earlier, if it is still the one in its place."""
    if is_file_at(place, known):
        OwnFile.adopt(place, known).drop()


class _Own:
    def write(self, data: bytes) -> None:
        self.write_part(data)
        self.sync()

    def write_part(self, data: bytes) -> None:
        left = memoryview(data)
        while left:
            left = left[os.write(self.fd, left):]

    def sync(self) -> None:
        os.fsync(self.fd)

    def read_back(self, block: int = 4 * 1024 * 1024):
        """What is in it, read through the open file itself: on Windows nobody can open it by name meanwhile."""
        os.lseek(self.fd, 0, os.SEEK_SET)
        return iter(lambda: os.read(self.fd, block), b"")

    def size(self) -> int:
        return os.fstat(self.fd).st_size

    def _check(self, known) -> None:
        now = os.fstat(self.fd)
        if known is not None and not (os.path.samestat(now, known) and now.st_size == known.st_size):
            self.close()
            raise OSError(f"{self.place.name} was replaced by another file")

    def close(self) -> None:
        if self.fd is not None:
            fd, self.fd = self.fd, None
            os.close(fd)

    __del__ = close

    def __enter__(self):
        return self

    def __exit__(self, kind, *_exc):
        """In a with block a file that got no name is removed."""
        if self.named:
            self.close()
        else:
            self.drop()


class _WatchedFile(_Own):
    """Off Windows a file can't be held, so it is known by its number and looked at before and after every step."""

    fd = None
    named = False

    def __init__(self, place: Path, _flags: int = os.O_RDWR | os.O_CREAT | os.O_EXCL):
        self.place = place
        self.fd = os.open(place, _flags, 0o600)
        self.known = os.fstat(self.fd)

    @classmethod
    def adopt(cls, place: Path, known=None):
        """Take over a finished file that another program made. known: what it looked like when it was checked."""
        own = cls(place, os.O_RDONLY | os.O_NOFOLLOW)
        own._check(known)
        return own

    def there(self) -> bool:
        return is_file_at(self.place, self.known)

    def give(self, path: Path, replace: bool = False) -> None:
        """Its name, in one step. Another file with that name is never replaced, unless asked."""
        if not self.there():
            raise OSError(f"{self.place.name} was replaced by another file")
        # When it may replace: first a name nobody can know, so nobody can put another file there
        first = self.place.with_name(f"{self.place.name}.{secrets.token_hex(8)}.new.tmp") if replace else path
        os.link(self.place, first)
        if not is_file_at(first, self.known):
            got, kept = _look(first), _look(self.place)
            if got and kept and got.st_nlink > 1 and os.path.samestat(got, kept):
                os.unlink(first)  # the strange file loses the name it got here, and keeps its own
            raise OSError(f"another file took the place of {path.name}")
        if replace:
            os.replace(first, path)
        old, self.place, self.named = self.place, path, True
        self._take_away(old)

    def _take_away(self, place: Path) -> None:
        """Moved out of everyone's way first, and looked at there."""
        if not is_file_at(place, self.known):
            return
        away = place.with_name(f"{place.name}.{secrets.token_hex(8)}.away.tmp")
        os.rename(place, away)
        if is_file_at(away, self.known):
            os.unlink(away)
        elif _look(place) is None:
            os.rename(away, place)

    def drop(self) -> None:
        try:
            self._take_away(self.place)
        finally:
            self.close()  # open until here, so the file's number cannot have gone to another file


class _HeldFile(_Own):
    """Windows: written, named and if need be removed through one open handle. Until it is closed nobody else can open,
    rename, delete or replace it. The same way as in Pick Board."""

    fd = None
    named = False

    def __init__(self, place: Path, _new: bool = True):
        import ctypes
        import msvcrt
        from ctypes import wintypes
        self._ctypes, self._types, self.place = ctypes, wintypes, place
        k32 = self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.SetFileInformationByHandle.restype = wintypes.BOOL
        read, write, delete, share_read = 0x80000000, 0x40000000, 0x00010000, 0x1
        create_new, open_existing, normal, the_link_itself = 1, 3, 0x80, 0x00200000
        handle = k32.CreateFileW(str(place), read | delete | (write if _new else 0), share_read, None,
                                 create_new if _new else open_existing, normal if _new else the_link_itself, None)
        if handle is None or handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = handle
        self.fd = msvcrt.open_osfhandle(handle, (os.O_RDWR if _new else os.O_RDONLY) | os.O_BINARY)  # closes the handle too
        self.known = os.fstat(self.fd)

    @classmethod
    def adopt(cls, place: Path, known=None):
        own = cls(place, False)
        own._check(known)
        return own

    def _tell(self, kind: int, info) -> None:
        if not self._k32.SetFileInformationByHandle(self._handle, kind, self._ctypes.byref(info), self._ctypes.sizeof(info)):
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def there(self) -> bool:
        return True  # held

    def give(self, path: Path, replace: bool = False) -> None:
        ctypes, types = self._ctypes, self._types
        words = os.path.abspath(path).encode("utf-16-le")
        room = ctypes.c_ubyte * (len(words) + 2)  # not c_char: that would stop at the first zero byte

        class Rename(ctypes.Structure):  # FILE_RENAME_INFO
            _fields_ = [("replace", types.DWORD), ("root", types.HANDLE), ("length", types.DWORD), ("name", room)]

        self._tell(3, Rename(int(replace), None, len(words), room.from_buffer_copy(words + b"\0\0")))
        self.place, self.named = path, True

    def drop(self) -> None:
        try:
            self._tell(4, self._types.BOOLEAN(1))  # FILE_DISPOSITION_INFO: gone when it is closed
        finally:
            self.close()


OwnFile = _HeldFile if os.name == "nt" else _WatchedFile
