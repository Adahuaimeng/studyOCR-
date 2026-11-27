"""Render an annotated question set and score the full local OCR pipeline."""

import argparse
import json
from pathlib import Path
from collections import Counter

from PIL import Image, ImageDraw, ImageFont

from ocr_core import LocalOcr, Rect
from question_detection import propose_questions
from question_regions import QuestionRole
from study import StudyPage


TOPICS = (
    ("一次函数", "哪项是函数图像与纵轴的交点"),
    ("三角形", "求三角形的面积"),
    ("圆的周长", "求圆的半径和周长"),
    ("一元二次方程", "下列数值中哪一个是方程的根"),
    ("表格统计", "根据频数求总数"),
    ("等差数列", "求第十项的值"),
    ("平行线", "下列说法哪一个正确"),
    ("速度与路程", "求全程的平均速度"),
    ("正方体表面积", "求这个物体的表面积"),
    ("温度与时间", "下列结论哪项符合题意"),
    ("百分数", "求增加后的数值"),
    ("概率与样本", "求摸到红球的概率"),
)


def render_sheet(index, font_path):
    image = Image.new("RGB", (1280, 1520), "white")
    draw = ImageDraw.Draw(image)
    title_font = ImageFont.truetype(font_path, 33)
    font = ImageFont.truetype(font_path, 27)
    topic, task = TOPICS[index]
    columns = 2 if index % 3 != 0 else 1
    headings = ("一、选择题", "二、解答题", "三、计算题")
    draw.text((64, 35), f"{headings[index % 3]}（{topic}练习）", font=title_font, fill="black")
    expected, diagrams = {}, {}
    for offset in range(5):
        number = 1 + 5 * index + offset
        column = int(columns == 2 and offset >= 3)
        row = offset - 3 if column else offset
        x, y = 65 + 620 * column, 117 + row * 272
        label = f"{number}." if index % 2 else f"第{number}题"
        stem = f"{label} 已知{topic}的初始数据为 {number}，"
        expected[number] = (x, y)
        draw.text((x, y), stem, font=font, fill="black")
        draw.text((x, y + 36), f"{task}，并说明理由。", font=font, fill="black")
        if offset == index % 5:
            fx, fy = (x + 370 if columns == 1 else x + 250), y + 87
            diagrams[number] = Rect(fx, fy, fx + 188, fy + 105)
            draw.line([(fx, fy), (fx, fy + 104), (fx + 188, fy + 104)], fill="black", width=5)
            draw.line([(fx + 7, fy + 92), (fx + 66, fy + 28), (fx + 130, fy + 61), (fx + 183, fy + 9)],
                      fill="black", width=5)
            draw.text((fx + 10, fy + 114), f"第{number}题图", font=font, fill="black")
        if index % 3 == 0:
            draw.text((x, y + 75), "A. 甲值     B. 乙值", font=font, fill="black")
            draw.text((x, y + 111), "C. 丙值     D. 丁值", font=font, fill="black")
        elif index % 3 == 1:
            draw.text((x, y + 73), "（1）列出算式。", font=font, fill="black")
            draw.text((x, y + 108), "（2）检查结果。", font=font, fill="black")
        draw.text((x, y + 194), "【答案】乙值", font=font, fill="black")
        draw.text((x, y + 228), "【解析】代入数据进行计算。", font=font, fill="black")
    return image, expected, diagrams


def score_sheet(engine, index, font):
    image, expected, diagrams = render_sheet(index, font)
    page = StudyPage(f"样页 {index + 1}", image, scan=engine.recognize(image))
    predictions = propose_questions([page])
    assigned, results = set(), []
    for question in predictions:
        part = question.parts[0]
        number = next((number for number, (x, y) in expected.items()
                       if number not in assigned and abs(part.bounds.top - y) <= 20
                       and abs(part.bounds.left - x) <= 55), None)
        if number is not None:
            assigned.add(number)
        figures = [part.bounds for part in question.parts if part.role == QuestionRole.FIGURE]
        results.append((number, question.label, figures,
                        {part.role for part in question.parts}))
    found_figures = []
    for number, _, boxes, _ in results:
        if number not in diagrams:
            continue
        target = diagrams[number]
        for box in boxes:
            if ((overlap := target.intersection(box))
                    and overlap.width * overlap.height >= target.width * target.height * 0.8):
                found_figures.append(number)
                break
    return {
        "expected": len(expected), "detected": len(predictions), "correct": len(assigned),
        "missed": sorted(set(expected) - assigned),
        "unmatched": [label for number, label, _, _ in results if number is None],
        "answer_sections": sum(number is not None and QuestionRole.ANSWER in roles
                               for number, _, _, roles in results),
        "analysis_sections": sum(number is not None and QuestionRole.ANALYSIS in roles
                                 for number, _, _, roles in results),
        "expected_figure_numbers": list(diagrams), "found_figure_numbers": found_figures,
        "unexpected_figures": sum(len(boxes) for _, _, boxes, _ in results) - len(found_figures),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--font", type=Path, required=True, help="中文字体，如 C:/Windows/Fonts/msyh.ttc")
    args = parser.parse_args()
    engine = LocalOcr()
    sheets = [score_sheet(engine, index, args.font) for index in range(len(TOPICS))]
    totals = Counter()
    for sheet in sheets:
        totals.update({key: value for key, value in sheet.items() if isinstance(value, int)})
    f1 = 2 * totals["correct"] / (totals["expected"] + totals["detected"])
    figures = sum(len(sheet["found_figure_numbers"]) for sheet in sheets)
    required_figures = sum(len(sheet["expected_figure_numbers"]) for sheet in sheets)
    print(json.dumps({"boundary_f1": f1, **totals, "figures_correct": figures,
                      "figures_required": required_figures, "sheets": sheets}, ensure_ascii=False, indent=2))
    return 0 if f1 >= .9 and figures == required_figures and not totals["unexpected_figures"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
