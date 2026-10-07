"""Public Fanqie ranking metadata only; no device, login or text decryption.

Protocol observed on 2026-10-07 in the official site's public browser bundle.
Keep the origin, query keys and first-page bound fixed; never execute site JS.
"""
import re
import unicodedata
from urllib.parse import urlencode

PROVIDER = 'fanqie-public-rank-v1'
HOST = 'fanqienovel.com'
MAX_ITEMS = 10


def query_url(category, limit):
    if (not isinstance(category, str) or not re.fullmatch(r'[01]_[12]_[1-9][0-9]{0,5}', category)
            or type(limit) is not int or not 1 <= limit <= MAX_ITEMS):
        raise ValueError('Expected gender_rankMold_categoryId and limit 1-10')
    gender, mold, category_id = category.split('_')
    return 'https://' + HOST + '/api/rank/category/list?' + urlencode(dict(
        app_id=2503, rank_list_type=3, offset=0, limit=10, category_id=category_id,
        rank_version='', gender=gender, rankMold=mold))


def parse_response(result, category, limit):
    query_url(category, limit)
    if not isinstance(result, dict) or type(result.get('code')) is not int or result['code'] != 0:
        raise ValueError('Ranking response rejected')
    data = result.get('data')
    if not isinstance(data, dict) or not isinstance(data.get('book_list'), list):
        raise ValueError('Missing ranking list')
    rows = data['book_list']
    # Empty/challenge responses never become a successful "zero hot books".
    if not 1 <= len(rows) <= MAX_ITEMS:
        raise ValueError('Invalid ranking count')
    books, seen = [], set()
    for position, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError('Invalid ranking item')
        book_id, title = row.get('bookId'), row.get('bookName')
        if (not isinstance(book_id, str) or not re.fullmatch(r'[0-9]{10,24}', book_id)
                or book_id in seen or type(row.get('currentPos')) is not int
                or row['currentPos'] != position or not isinstance(title, str)
                or not 1 <= len(title.strip()) <= 160):
            raise ValueError('Invalid ranking item')
        if str(row.get('curent_category_id')) != category.split('_')[2]:
            raise ValueError('Ranking category mismatch')
        seen.add(book_id)
        # The official response contains private-use font glyphs. Do not guess
        # or decode them; IDs/positions remain usable as public metadata.
        if any(unicodedata.category(ch).startswith('C') for ch in title):
            title = '番茄作品 ' + book_id + '（书名请在原站查看）'
        books.append(dict(item_id=book_id, title=title.strip(), url='https://' + HOST + '/page/' + book_id))
    return books[:limit]
