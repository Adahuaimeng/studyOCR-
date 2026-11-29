"""Render only the prepared exercise content and fresh figure crops."""

from io import BytesIO
from itertools import chain, pairwise
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate

from exports import pdf_fonts, pdf_text_runs
from handout import CONTENT_WIDTH, HEIGHT, MARGIN, STYLES, WIDTH
from handout_render import word_styles
from question_regions import QuestionRole as Role, ROLE_LABELS
from worksheet import PRIVATE_ROLES


STUDENT_TITLE = "练习 · 学生版"
TEACHER_TITLE = "练习 · 教师版"


def paragraph_items(questions):
    for number, question in enumerate(questions, 1):
        yield "heading", f"第{number}题", None
        previous = None
        for part in question:
            if part.role in (Role.ANSWER, Role.ANALYSIS) and (part.role != previous or part.png):
                yield "callout_label", f"第{number}题 · {ROLE_LABELS[part.role]}", None
            previous = part.role
            if part.png:
                yield "picture", "", part
            else:
                yield ("option" if part.role == Role.OPTION else "paragraph"), part.text, None


def figure_size(part):
    width, height = part.size
    scale = min(CONTENT_WIDTH / width, 270 / height, 0.65)
    return width * scale, height * scale


def layout_items(questions):
    for (role, value, part), (_, _, following) in pairwise(chain(
        paragraph_items(questions), (("", "", None),)
    )):
        yield role, value, part, following is not None


def save_word(path, questions, title):
    document = Document()
    properties = document.core_properties
    properties.title, properties.author, properties.comments = title, "", ""
    section = document.sections[0]
    section.page_width, section.page_height = Pt(WIDTH), Pt(HEIGHT)
    section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Pt(MARGIN)
    styles = word_styles(document)
    document.add_paragraph(title, style=styles["title"])
    for role, value, image, keep in layout_items(questions):
        if not image:
            paragraph = document.add_paragraph(value, style=styles[role])
            if keep:
                paragraph.paragraph_format.keep_with_next = True
        else:
            paragraph = document.add_paragraph()
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            width, height = figure_size(image)
            paragraph.add_run().add_picture(BytesIO(image.png), width=Pt(width), height=Pt(height))
    document.save(path)


def save_pdf(path, questions, title):
    fonts = pdf_fonts()

    def paragraph(value, role, keep=False):
        style = STYLES[role]
        props = ParagraphStyle(role, fontName=fonts[0], fontSize=style.size, leading=style.leading,
                               leftIndent=style.indent, spaceBefore=style.before, spaceAfter=style.after,
                               keepWithNext=keep or role in ("title", "heading", "callout_label"), wordWrap="CJK")
        markup = "".join(f'<font name="{font}">{escape(part)}</font>' for font, part in pdf_text_runs(value, fonts))
        return Paragraph(markup, props)

    story = [paragraph(title, "title")]
    for role, value, part, keep in layout_items(questions):
        if part:
            picture = Image(BytesIO(part.png), *figure_size(part))
            picture.hAlign, picture.spaceAfter = "CENTER", 6
            story.append(picture)
        else:
            story.append(paragraph(value, role, keep))
    SimpleDocTemplate(str(path), pagesize=(WIDTH, HEIGHT), leftMargin=MARGIN, rightMargin=MARGIN,
                      topMargin=MARGIN, bottomMargin=MARGIN, title=title, author="", subject="").build(story)


def save_worksheet(path, worksheet, *, student):
    if student and (worksheet.issues or any(
        part.role in PRIVATE_ROLES for question in worksheet.student for part in question
    )):
        raise ValueError("学生版还有待解决的分区问题")
    suffix = Path(path).suffix.lower()
    if suffix not in (".docx", ".pdf"):
        raise ValueError("练习文档请选择 .docx 或 .pdf")
    questions = worksheet.student if student else worksheet.teacher
    title = STUDENT_TITLE if student else TEACHER_TITLE
    (save_word if suffix == ".docx" else save_pdf)(path, questions, title)
