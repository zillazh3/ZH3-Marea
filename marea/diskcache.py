"""Results kept on disk between runs: computed once, then read back. A cache that cannot be read or written only costs the time
of computing again, and deleting the folder is always safe."""
import contextlib
import hashlib
import logging
import os
import tempfile
from dataclasses import fields
from functools import cache
from pathlib import Path

import numpy as np

from marea.paths import app_data

log = logging.getLogger(__name__)


def root() -> Path:
    return app_data() / "cache"


def digest(*parts) -> str:
    """A file name for these inputs. Arrays count by their content, anything else by its repr."""
    h = hashlib.sha1()  # not security: it only has to tell inputs apart, and it is the fast one on a 4 minute song
    for part in parts:
        if isinstance(part, np.ndarray):
            h.update(repr((part.shape, part.dtype.str)).encode())
            h.update(np.ascontiguousarray(part))
        else:
            h.update(repr(part).encode())
    return h.hexdigest()


def write_fields(handle, value) -> None:
    """A dataclass of numbers, arrays and lists of numbers, as npz; a field that is None is left out."""
    np.savez_compressed(handle, **{f.name: v for f in fields(value) if (v := getattr(value, f.name)) is not None})


def read_fields(file) -> dict:
    """The fields back: single values as Python numbers, the rest as arrays."""
    with np.load(file) as stored:
        return {name: (a.item() if a.ndim == 0 else a) for name, a in ((n, stored[n]) for n in stored.files)}


@cache
def _prune(folder: Path, cap_bytes: int) -> None:
    """Once per run and folder: the longest unused files go when it passes its cap."""
    files = sorted(((f.stat(), f) for f in folder.iterdir()), key=lambda item: item[0].st_mtime, reverse=True)
    total = 0
    for stat, f in files:
        total += stat.st_size
        if total > cap_bytes:
            f.unlink(missing_ok=True)


def remembered(kind: str, name: str, compute, read, write, cap_bytes: int):
    """`compute()` once ever, kept in `<root>/<kind>/<name>`. `read(file)` gives the value back and `write(handle, value)` saves
    it; a None is not saved."""
    file = None
    try:
        file = root() / kind / name
        value = read(file)
        with contextlib.suppress(OSError):
            os.utime(file)  # used now: last in line to be pruned
        return value
    except FileNotFoundError:
        pass
    except Exception:  # a damaged file is computed and written again
        log.warning("cache not readable: %s", file, exc_info=True)
    value = compute()
    if value is not None and file is not None:
        part = None
        try:
            file.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=file.parent, suffix=".part", delete=False) as handle:
                part = Path(handle.name)
                write(handle, value)
            os.replace(part, file)  # a half written file never gets the real name
            _prune(file.parent, cap_bytes)
        except Exception:
            log.warning("cache not writable: %s", file, exc_info=True)
        finally:
            if part is not None:
                with contextlib.suppress(OSError):
                    part.unlink(missing_ok=True)
    return value
