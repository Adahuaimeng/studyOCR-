"""Detect new, stable images in an explicitly enabled folder."""

from dataclasses import dataclass
import os
from pathlib import Path
from time import monotonic

from PIL import Image

from batch_jobs import INPUT_ERRORS, folder_images, folder_source
from ocr_core import open_image
from study import image_key


QUIET_SECONDS = 2.0


def file_stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def open_settled_file(path):
    if os.name != "nt":
        return path.open("rb")

    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING. Other writers must have closed their handles.
    handle = create(str(path), 0x80000000, 1, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (32, 33):  # Sharing / lock violation
            raise BlockingIOError(error, "文件仍被其他程序占用", str(path))
        raise ctypes.WinError(error)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    return os.fdopen(fd, "rb")


@dataclass
class Observation:
    stamp: tuple
    since: float
    handled: bool = False


@dataclass(frozen=True)
class WatchResult:
    started: bool = False
    relative: str = ""
    path: Path | None = None
    image: Image.Image | None = None
    key: tuple | None = None
    error: str = ""


class FolderWatch:
    def __init__(self, folder, *, recursive=False):
        self.folder = Path(folder).resolve()
        self.recursive = recursive
        self.observations = None

    def poll(self, max_pixels, *, now=None):
        now = monotonic() if now is None else now
        previous = self.observations
        observed = {}
        for candidate in folder_images(self.folder, recursive=self.recursive):
            relative = candidate.relative_to(self.folder).as_posix()
            try:
                path = folder_source(self.folder, relative)
                stamp = file_stamp(path.stat())
            except (FileNotFoundError, ValueError):
                continue
            old = previous.get(relative) if previous is not None else None
            observed[relative] = old if old and old.stamp == stamp else Observation(stamp, now, previous is None)
        self.observations = observed
        if previous is None:
            return WatchResult(started=True)

        for relative, observation in observed.items():
            if observation.handled or now - observation.since < QUIET_SECONDS:
                continue
            try:
                path = folder_source(self.folder, relative)
                with open_settled_file(path) as stream:
                    # Windows path stat and handle stat can represent ctime differently.
                    if file_stamp(os.fstat(stream.fileno()))[:4] != observation.stamp[:4]:
                        continue
                    image = open_image(stream, max_pixels=max_pixels)
                    if file_stamp(path.stat()) != observation.stamp:
                        continue
                    key = image_key(image)
            except (BlockingIOError, FileNotFoundError):
                continue
            except INPUT_ERRORS as error:
                observation.handled = True
                return WatchResult(relative=relative, error=str(error) or type(error).__name__)
            observation.handled = True
            return WatchResult(relative=relative, path=path, image=image, key=key)
        return WatchResult()
