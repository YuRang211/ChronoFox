"""Shared Markdown preview for sticky notes and the hub memo editor."""

import re

from PySide6.QtCore import QUrl
from PySide6.QtGui import QFontMetricsF, QImageReader, QTextCursor
from PySide6.QtWidgets import QTextBrowser


def render_memo_preview(preview: QTextBrowser, text: str) -> None:
    """보기 모드 줄 간격을 수정 모드와 맞추기 위해 마크다운 단락 마진을 제거합니다."""
    preview.setTabStopDistance(QFontMetricsF(preview.font()).horizontalAdvance("    "))
    preview.setMarkdown(memo_preview_markdown(text))
    document = preview.document()
    metrics = QFontMetricsF(document.defaultFont())
    indent_width = metrics.horizontalAdvance("99. ")
    block = document.firstBlock()
    while block.isValid():
        text_list = block.textList()
        if text_list is not None:
            indent_width = max(indent_width, metrics.horizontalAdvance(text_list.itemText(block) + " "))
        cursor = QTextCursor(block)
        block_format = block.blockFormat()
        block_format.setTopMargin(0)
        block_format.setBottomMargin(0)
        cursor.setBlockFormat(block_format)
        block = block.next()

    # Qt의 기본 40px 대신 번호가 들어갈 폭만 확보하고 중첩/이어쓰기 단계는 유지한다.
    document.setIndentWidth(indent_width)

    fit_memo_preview_images(preview)


def fit_memo_preview_images(preview: QTextBrowser) -> None:
    """외부 이미지의 원본 비율을 유지하며 메모 폭에 맞춥니다."""
    document = preview.document()
    available = max(1, preview.viewport().width() - 28)
    block = document.firstBlock()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if fragment.charFormat().isImageFormat():
                image_format = fragment.charFormat().toImageFormat()
                url = QUrl(image_format.name())
                if url.isLocalFile():
                    size = QImageReader(url.toLocalFile()).size()
                    if size.isValid():
                        width = min(size.width(), available)
                        image_format.setWidth(width)
                        image_format.setHeight(size.height() * width / size.width())
                        cursor = QTextCursor(document)
                        cursor.setPosition(fragment.position())
                        cursor.setPosition(fragment.position() + fragment.length(), QTextCursor.KeepAnchor)
                        cursor.setCharFormat(image_format)
            iterator += 1
        block = block.next()


def memo_preview_markdown(text: str) -> str:
    """일반 줄바꿈을 보존하되 목록·코드의 Markdown 문단 경계는 유지한다."""
    lines = text.splitlines()
    following = [""] * len(lines)
    next_line = ""
    for index in range(len(lines) - 1, -1, -1):
        following[index] = next_line
        if lines[index].strip():
            next_line = lines[index]
    rendered = []
    fence = ""
    list_indent = None
    list_columns = []
    in_indented_code = False
    can_continue = False
    preserve_list_block = False
    in_quote = False
    previous = ""
    for index, line in enumerate(lines):
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        marker = re.match(r"^\s*(`{3,}|~{3,})(.*)$", expanded)
        if fence:
            rendered.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = ""
            continue
        if line.strip():
            while list_columns and indent < list_columns[-1]:
                list_columns.pop()
        content_column = list_columns[-1] if list_columns else 0
        starts_paragraph = index == 0 or not lines[index - 1].strip()
        if line.strip() and indent >= content_column + 4 and (starts_paragraph or in_indented_code):
            # Indented code can contain list/fence markers; classify its container first.
            rendered.append(line)
            in_indented_code = True
            can_continue = False
            previous = line
            continue
        if line.strip():
            in_indented_code = False
        if marker:
            fence = marker[1]
            rendered.append(line)
            can_continue = False
            preserve_list_block = False
            continue
        # Quote containers keep their original Markdown, including nested lists/code.
        if re.match(r"^ {0,3}>", expanded):
            rendered.append(line)
            in_quote = True
            previous = line
            can_continue = False
            continue
        item = re.match(r"^(\s*)(?:[-+*]|\d+[.)])(?:[ \t]+|$)", expanded)
        if not line.strip():
            can_continue = False
            preserve_list_block = False
            in_quote = False
            next_text = following[index].expandtabs(4)
            next_indent = len(next_text) - len(next_text.lstrip(" \t"))
            next_item = re.match(r"^\s*(?:[-+*]|\d+[.)])(?:[ \t]+|$)", next_text)
            continues_list = list_indent is not None and next_text and (next_item or next_indent >= list_indent)
            continues_code = previous.startswith(("    ", "\t")) and next_text.startswith(("    ", "\t"))
            if continues_list or continues_code:
                rendered.append("")
            else:
                list_indent = None
                list_columns.clear()
                in_indented_code = False
                # 실제 문단 경계 사이에 빈 줄을 두어 앞 목록의 항목으로 흡수되지 않게 한다.
                rendered.extend(("", "\u00a0", ""))
            continue
        previous = line
        next_text = lines[index + 1].expandtabs(4) if index + 1 < len(lines) else ""
        setext_next = next_text.startswith(" " * content_column) and re.match(
            r"^ {0,3}(?:=+|-+)[ \t]*$", next_text[content_column:],
        )
        contained_start = list_indent is not None and indent >= list_indent and (
            setext_next or re.match(
                r"(?:#{1,6}(?:\s|$)|(?:\*\s*){3,}$|(?:-\s*){3,}$|(?:_\s*){3,}$|=+[ \t]*$"
                r"|\[[^\]]+\]:|<(?:/?[A-Za-z][\w-]*(?=[ \t/>]|$)|!--))",
                expanded.lstrip(" "),
            )
        )
        if item and not contained_start:
            preserve_list_block = False
        if contained_start or (preserve_list_block and list_indent is not None and indent >= list_indent):
            # A separator before a block marker makes Qt parse it as literal text.
            # Preserve this block's remaining lines until a paragraph/list boundary.
            preserve_list_block = True
            can_continue = False
            rendered.append(line)
            continue
        interrupt = re.match(r"^ {0,3}(?:#{1,6}(?:\s|$)|(?:\*\s*){3,}$|(?:-\s*){3,}$|(?:_\s*){3,}$)", expanded)
        if interrupt and (list_indent is None or indent < list_indent):
            list_indent = None
            list_columns.clear()
            in_quote = False
            rendered.append(line)
            can_continue = False
            continue
        if list_indent is not None and not item and indent < list_indent and not in_quote:
            # 메모의 일반 줄은 Markdown의 암묵적 목록 이어쓰기로 합치지 않는다.
            rendered.append("")
            list_indent = None
            list_columns.clear()
        if item:
            # Keep the outer list's content column when entering a nested item.
            list_indent = min(list_indent, item.end()) if list_indent is not None else item.end()
            while list_columns and indent < list_columns[-1]:
                list_columns.pop()
            list_columns.append(item.end())
        if list_indent is not None and not item and not in_indented_code and can_continue:
            # Qt turns Markdown hard breaks into extra bullets; a Unicode line separator
            # keeps the continuation on a new visual line inside the same list item.
            leading = len(line) - len(line.lstrip(" \t"))
            rendered[-1] = rendered[-1].rstrip(" ")
            rendered.append(line[:leading] + "\u2028" + line[leading:])
        elif list_indent is not None or in_quote or in_indented_code:
            rendered.append(line)
        else:
            rendered.append(line + "  ")
        can_continue = not in_indented_code
    return "\n".join(rendered)

