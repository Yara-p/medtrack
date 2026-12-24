"""文本归一化：全角转半角、大小写、标点、空白。别名查找和 OCR 校验共用。"""
import re
import unicodedata

_SEPARATORS = re.compile(r"[\s\-_·•.,，。:：;；()\[\]{}【】/\\'\"“”‘’]+")


def to_halfwidth(text: str) -> str:
    """NFKC 会把全角字母数字、全角括号等转成半角。"""
    return unicodedata.normalize("NFKC", text)


def normalize_alias(text: str) -> str:
    """'谷丙转氨酶(ALT)'、'ＡＬＴ'、'alt ' → 可比较的统一形式。"""
    s = to_halfwidth(text).strip().lower()
    return _SEPARATORS.sub("", s)
