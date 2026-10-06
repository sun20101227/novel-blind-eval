"""Refresh/check content versions after replacing a bundled font. No downloads."""
import argparse
import hashlib
from pathlib import Path
import re


def versioned_css(root):
    source = (root / 'fonts.css').read_text(encoding='utf-8')
    digests = {}
    def replace(match):
        name = match[1]
        if name not in digests:
            digests[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()[:12]
        return f'url(/static/fonts/{name}?v={digests[name]})'
    return source, re.sub(r'url\(/static/fonts/([0-9a-f]+\.woff2)(?:\?v=[0-9a-f]+)?\)', replace, source)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1] / 'static' / 'fonts'
    before, after = versioned_css(root)
    if args.check:
        if before != after:
            raise SystemExit('Font URLs are stale; run python tools/version_font_assets.py')
    elif before != after:
        (root / 'fonts.css').write_text(after, encoding='utf-8', newline='\n')
