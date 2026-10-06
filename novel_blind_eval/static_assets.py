"""Bounded cache of public static files only; never pages or API responses."""
import gzip
import hashlib
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=64)
def _read(path, mtime_ns, size, ctime_ns):
    data = Path(path).read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    packed = None
    if Path(path).suffix in ('.css', '.js', '.svg') and len(data) >= 512:
        value = gzip.compress(data, compresslevel=6, mtime=0)
        if len(value) < len(data):
            packed = value
    return data, digest, packed


def read(path):
    info = path.stat()
    return _read(str(path), info.st_mtime_ns, info.st_size, info.st_ctime_ns)


def accepts_gzip(header):
    qualities = {}
    for item in header.lower().split(','):
        name, *params = item.strip().split(';')
        quality = 1.0
        for param in params:
            key, _, value = param.strip().partition('=')
            if key == 'q':
                try:
                    quality = float(value)
                    if not 0 <= quality <= 1:
                        quality = 0
                except ValueError:
                    quality = 0
        qualities[name.strip()] = quality
    return qualities.get('gzip', qualities.get('*', 0)) > 0


def matches(header, etag):
    # If-None-Match uses weak comparison for GET. Never used for private pages.
    return any(value.strip().removeprefix('W/') in ('*', etag) for value in header.split(','))
