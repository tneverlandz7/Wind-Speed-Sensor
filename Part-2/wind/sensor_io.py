"""Small persistence/validation primitives shared by the sensor programs."""

import hashlib
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

FORMAT_VERSION = 3


class UnsupportedFormatError(ValueError):
    """A file belongs to a different sensor format."""

    def __init__(self, version):
        super().__init__('Unsupported file format. Rerun colour tuning, sensor setup and calibration.')
        self.version = version


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    ).hexdigest()


def finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{name} must be finite.')
    return float(value)


def write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w', dir=path.parent, suffix='.tmp', delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(payload, stream, indent=2, allow_nan=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_versioned(path, field='version'):
    payload = json.loads(Path(path).read_text())
    version = payload.get(field) if isinstance(payload, dict) else None
    if type(version) is not int or version != FORMAT_VERSION:
        raise UnsupportedFormatError(version)
    return payload


def new_run_folder(root, prefix):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_')
    return Path(tempfile.mkdtemp(prefix=prefix + '_' + stamp, dir=root))
