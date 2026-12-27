"""設備 API 回的內容在交給解析器之前先整理一次。

設備 API 把設備畫面包成網頁回來，而且每一行常用空白補到固定寬度：
- 網頁的標籤拿掉、換行標籤變成真的換行、跳脫字元（&lt; &nbsp; …）換回原字。
- 每一行尾巴的空白去掉，連續好幾行空白只留一行。
行裡面的空白不動：表格是靠空白對齊欄位的。
"""
from __future__ import annotations

import html
import re

# 只認這些網頁標籤。設備自己的提示字元也長得像標籤（<主機名稱>），不能一起拿掉
_TAGS = (
    "html|head|body|title|meta|link|style|script|pre|code|tt|samp|p|div|span|font|"
    "b|i|u|em|strong|a|br|hr|table|thead|tbody|tfoot|tr|td|th|ul|ol|li|h[1-6]|center"
)
_LOOKS_LIKE_HTML = re.compile(rf"<!doctype|</?(?:{_TAGS})\b[^<>]*>|&(?:nbsp|lt|gt|amp|quot|#\d+);", re.I)
_HIDDEN = re.compile(r"<(script|style|head)\b[^<>]*>.*?</\1\s*>", re.I | re.S)
_COMMENT = re.compile(r"<!--.*?-->|<!doctype[^<>]*>", re.I | re.S)
_BREAK = re.compile(r"<br\b[^<>]*>|</(?:p|div|tr|li|h[1-6]|table|pre)\s*>", re.I)
_TAG = re.compile(rf"</?(?:{_TAGS})\b[^<>]*>", re.I)
_BLANK_RUN = re.compile(r"\n{3,}")


def clean(raw: str) -> str:
    text = raw or ""
    if text.lstrip()[:1] in ("{", "["):   # JSON：不是設備畫面，原樣交出去
        return text
    if _LOOKS_LIKE_HTML.search(text):
        in_pre = re.search(r"<pre\b", text, re.I) is not None
        text = _COMMENT.sub("", _HIDDEN.sub("", text))
        if not in_pre and re.search(r"<br\b", text, re.I):
            # 沒有 <pre> 的網頁，原始碼裡的換行不算換行，換行只看 <br> 這類標籤
            text = re.sub(r"(<br\b[^<>]*>)[ \t]*\r?\n", r"\1", text)
            text = re.sub(r"[ \t]*\r?\n[ \t]*", " ", text)
        text = _TAG.sub("", _BREAK.sub("\n", text))
        text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return _BLANK_RUN.sub("\n\n", text).strip("\n")
