"""Publish related files together and preserve existing destinations."""

from contextlib import ExitStack
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def publish_files(outputs):
    with ExitStack() as cleanup:
        staged = []
        for target, write in outputs:
            with NamedTemporaryFile(dir=target.parent, suffix=target.suffix, delete=False) as handle:
                pending = Path(handle.name)
            cleanup.callback(pending.unlink, missing_ok=True)
            write(pending)
            staged.append((pending, target, pending.stat()))
        published = []
        try:
            for pending, target, stamp in staged:
                if os.name == "nt":
                    pending.rename(target)
                else:
                    os.link(pending, target)
                published.append((target, stamp))
        except OSError:
            for target, stamp in published:
                try:
                    if os.path.samestat(stamp, target.lstat()):
                        target.unlink()
                except OSError:
                    pass
            raise
