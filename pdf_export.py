# -*- coding: utf-8 -*-
"""
PDF-подборка для клиента.

Берёт финальный текст Копирайтера (подборка новостроек, ответ клиенту)
и делает аккуратную PDF-карточку, которую не стыдно отправить в WhatsApp:
шапка с названием и датой, текст с заголовками и списками, футер с контактом.
Без «внутренней кухни» — только сам текст.

Полностью офлайн: reportlab + системный шрифт macOS с кириллицей.
Файлы складываются в data/подборки/.
"""

import os
import re
from datetime import datetime
from typing import Optional

import logger as log_module

_BASE = os.path.dirname(os.path.abspath(__file__))
PDF_DIR = os.environ.get("PDF_DIR", os.path.join(_BASE, "data", "подборки"))

# Шрифты macOS с поддержкой кириллицы (по порядку предпочтения)
_FONT_CANDIDATES = [
    ("/System/Library/Fonts/Supplemental/Arial.ttf",
     "/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
    ("/System/Library/Fonts/Supplemental/Verdana.ttf",
     "/System/Library/Fonts/Supplemental/Verdana Bold.ttf"),
    ("/Library/Fonts/Arial.ttf", "/Library/Fonts/Arial Bold.ttf"),
]

ACCENT = "#2f5fa3"     # спокойный синий
TEXT_COLOR = "#22262e"
DIM = "#6b7280"


def _register_fonts():
    """Зарегистрировать кириллический шрифт. Возвращает (обычный, жирный)."""
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    for regular, bold in _FONT_CANDIDATES:
        if os.path.exists(regular):
            pdfmetrics.registerFont(TTFont("Main", regular))
            if os.path.exists(bold):
                pdfmetrics.registerFont(TTFont("MainB", bold))
                return "Main", "MainB"
            return "Main", "Main"
    # Крайний случай (кириллица может отображаться неверно)
    log_module.log_warning("PDF: кириллический TTF не найден, используется Helvetica")
    return "Helvetica", "Helvetica-Bold"


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _inline_md(text: str) -> str:
    """**жирный** → <b>, убрать прочую markdown-разметку."""
    text = _escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<!\w)\*(.+?)\*(?!\w)", r"<i>\1</i>", text)
    text = text.replace("`", "")
    return text


def make_pdf(text: str, title: str = "Подборка новостроек",
             client: str = "", contact: str = "",
             out_path: Optional[str] = None) -> str:
    """Собрать PDF из markdown-текста. Возвращает путь к файлу."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib import colors
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, HRFlowable)

    font, font_b = _register_fonts()
    os.makedirs(PDF_DIR, exist_ok=True)
    if not out_path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^\w\s-]", "", (client or title))[:40].strip() or "подборка"
        out_path = os.path.join(PDF_DIR, f"{safe}-{stamp}.pdf")

    st_title = ParagraphStyle("t", fontName=font_b, fontSize=19, leading=24,
                              textColor=colors.HexColor(ACCENT))
    st_meta = ParagraphStyle("m", fontName=font, fontSize=9.5, leading=13,
                             textColor=colors.HexColor(DIM))
    st_h = ParagraphStyle("h", fontName=font_b, fontSize=13, leading=17,
                          spaceBefore=10, spaceAfter=4,
                          textColor=colors.HexColor(ACCENT))
    st_p = ParagraphStyle("p", fontName=font, fontSize=10.5, leading=15.5,
                          spaceAfter=4, textColor=colors.HexColor(TEXT_COLOR))
    st_li = ParagraphStyle("li", parent=st_p, leftIndent=6 * mm,
                           bulletIndent=1.5 * mm)
    st_foot = ParagraphStyle("f", fontName=font, fontSize=9, leading=12,
                             textColor=colors.HexColor(DIM))

    story = [Paragraph(_escape(title), st_title)]
    meta = datetime.now().strftime("%d.%m.%Y")
    if client:
        meta = f"Для: {_escape(client)} · {meta}"
    story += [Spacer(1, 2 * mm), Paragraph(meta, st_meta), Spacer(1, 3 * mm),
              HRFlowable(width="100%", thickness=1.2,
                         color=colors.HexColor(ACCENT)),
              Spacer(1, 4 * mm)]

    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            story.append(Spacer(1, 2 * mm))
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", line)
        if m:
            story.append(Paragraph(_inline_md(m.group(2)), st_h))
            continue
        m = re.match(r"^\s*(?:[-*•]|\d+[.)])\s+(.*)", line)
        if m:
            story.append(Paragraph(_inline_md(m.group(1)), st_li,
                                   bulletText="•"))
            continue
        if re.match(r"^\s*([-=_*]\s?){3,}$", line):
            story.append(HRFlowable(width="100%", thickness=0.6,
                                    color=colors.HexColor("#d7dbe3")))
            continue
        story.append(Paragraph(_inline_md(line), st_p))

    if contact:
        story += [Spacer(1, 6 * mm),
                  HRFlowable(width="100%", thickness=0.6,
                             color=colors.HexColor("#d7dbe3")),
                  Spacer(1, 2 * mm), Paragraph(_escape(contact), st_foot)]

    doc = SimpleDocTemplate(
        out_path, pagesize=A4,
        leftMargin=18 * mm, rightMargin=18 * mm,
        topMargin=16 * mm, bottomMargin=16 * mm,
        title=title, author="Агенты-новостройки")
    doc.build(story)
    log_module.log_info(f"PDF создан: {out_path}")
    return out_path


def list_pdfs():
    os.makedirs(PDF_DIR, exist_ok=True)
    return sorted((n for n in os.listdir(PDF_DIR) if n.endswith(".pdf")),
                  reverse=True)
