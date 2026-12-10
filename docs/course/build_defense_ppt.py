"""Build the four-slide defense deck with python-pptx.

The deck is intentionally small: one page for the idea, one editable full-flow
diagram, one for the four-step improvement, one for evidence.  No animations,
no stock photos, no dense code screenshots.

Run from the repository root:

    python docs/course/build_defense_ppt.py
"""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from flow_diagram import add_flow_slide

OUTPUT = Path(__file__).resolve().parent / "defense-slides.pptx"

FONT = "Microsoft YaHei"
NAVY = RGBColor(17, 32, 46)
INK = RGBColor(34, 48, 63)
GRAY = RGBColor(100, 115, 130)
LIGHT = RGBColor(244, 247, 249)
LINE = RGBColor(214, 223, 230)
ACCENT = RGBColor(15, 118, 110)
ACCENT_PALE = RGBColor(226, 242, 240)
RED = RGBColor(178, 58, 48)
WHITE = RGBColor(255, 255, 255)
W, H = 13.333, 7.5


def _set_font(run, size, color, bold=False):
    run.font.name = FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    rpr = run._r.get_or_add_rPr()
    ea = rpr.find(qn("a:ea"))
    if ea is None:
        ea = rpr.makeelement(qn("a:ea"), {})
        rpr.append(ea)
    ea.set("typeface", FONT)


def text(slide, x, y, w, h, value, size=18, color=INK, bold=False,
         align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, spacing=1.05, margin=0):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.vertical_anchor = anchor
    frame.margin_left = frame.margin_right = Inches(margin)
    frame.margin_top = frame.margin_bottom = Inches(margin)
    lines = value.split("\n")
    for index, line in enumerate(lines):
        para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        para.alignment = align
        para.line_spacing = spacing
        run = para.add_run()
        run.text = line
        _set_font(run, size, color, bold)
    return box


def box(slide, x, y, w, h, fill=LIGHT, line=LINE, radius=True):
    shape = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,
        Inches(x), Inches(y), Inches(w), Inches(h),
    )
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.color.rgb = line
    shape.line.width = Pt(0.75)
    if radius:
        shape.adjustments[0] = 0.08
    return shape


def header(slide, number, kicker, title):
    text(slide, 0.65, 0.34, 8.5, 0.32, kicker, 12, ACCENT, True)
    text(slide, 0.65, 0.66, 11.9, 0.62, title, 30, NAVY, True, spacing=1.0)
    text(slide, 12.25, 0.40, 0.5, 0.3, f"{number:02d}", 12, GRAY, True,
         align=PP_ALIGN.RIGHT)
    box(slide, 0.65, 1.36, 12.03, 0.02, fill=NAVY, line=NAVY, radius=False)


def footer(slide, page, total=4, note="KiCad-PCB-Agent · AI Agent 电路板设计大作业"):
    box(slide, 0.65, 6.93, 12.03, 0.01, fill=LINE, line=LINE, radius=False)
    text(slide, 0.65, 7.02, 9.0, 0.25, note, 9, GRAY)
    text(slide, 11.9, 7.02, 0.78, 0.25, f"{page} / {total}", 9, GRAY,
         align=PP_ALIGN.RIGHT)


def slide_one(prs):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    text(slide, 0.65, 0.55, 8.0, 0.3, "AI Agent 电路板设计大作业 · 答辩", 12, ACCENT, True)
    text(slide, 0.65, 0.95, 11.5, 0.8, "KiCad-PCB-Agent", 42, NAVY, True)
    text(slide, 0.65, 1.82, 11.8, 0.55,
         "把“看起来对”变成“可以被证明对”", 24, ACCENT, True)
    text(slide, 0.65, 2.40, 11.6, 0.45,
         "一句中文需求 → KiCad 8 原理图 → 可选双层 PCB；模型只写意图，代码和 KiCad 做裁判。",
         14, GRAY)

    cards = [
        ("用户", "目标 / 接口 / 验收", "不读 IR 和 S 表达式"),
        ("模型", "计划 → 选型 → IR", "不写坐标，不写文件语法"),
        ("代码", "符号 / 布局 / 布线 / 比对", "不猜用户没说的功能"),
        ("KiCad", "ERC / 网表 / DRC", "给电气真值，不替人交付"),
    ]
    x0, y0, cw, gap = 0.65, 3.20, 2.86, 0.20
    for index, (name, what, limit) in enumerate(cards):
        x = x0 + index * (cw + gap)
        box(slide, x, y0, cw, 2.10, WHITE, LINE)
        box(slide, x, y0, 0.07, 2.10, ACCENT if index < 3 else NAVY,
            ACCENT if index < 3 else NAVY, radius=False)
        text(slide, x + 0.25, y0 + 0.22, cw - 0.4, 0.32, name, 18, NAVY, True)
        text(slide, x + 0.25, y0 + 0.70, cw - 0.42, 0.72, what, 13, INK, False, spacing=1.1)
        text(slide, x + 0.25, y0 + 1.48, cw - 0.42, 0.45, limit, 10.5, GRAY, False, spacing=1.05)

    box(slide, 0.65, 5.62, 12.03, 0.80, NAVY, NAVY)
    text(slide, 0.95, 5.76, 11.4, 0.48,
         "模型不写坐标  ·  代码不猜需求  ·  视觉不能改判",
         19, WHITE, True, anchor=MSO_ANCHOR.MIDDLE)
    text(slide, 0.65, 6.52, 12.0, 0.3,
         "四个真实用例的第三方评分是 2.6 / 5；分数不高，但每个失败都有原因和证据。",
         11.5, GRAY)
    footer(slide, 1)


def slide_two(prs):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    header(slide, 3, "开发历程", "四步改进：每一步补一个能说“不”的检查")

    steps = [
        ("11 月", "先能生成", "原理图能打开；但 DRC 全绿也可能不能用。", "发现：缺裁判"),
        ("12-01", "多候选", "classic / labels / ELK 并排；网表不过，不参与评分。", "加法器 5 个候选全 fail"),
        ("12-08", "独立审计", "ERC 0，但板子 3 处未连接；审计判 fail，板图不展示。", "DRC 不再是唯一裁判"),
        ("12-10", "门禁前移", "封装缺脚在建板前阻断；pcb_blocked 统一判 fail。", "NE555 DIP-4 进不了 PCB"),
    ]
    x0, y0, cw, gap = 0.65, 1.80, 2.86, 0.20
    for index, (when, name, body, tag) in enumerate(steps):
        x = x0 + index * (cw + gap)
        box(slide, x, y0, cw, 3.10, LIGHT if index % 2 == 0 else WHITE, LINE)
        text(slide, x + 0.22, y0 + 0.20, cw - 0.4, 0.28, when, 11, ACCENT, True)
        text(slide, x + 0.22, y0 + 0.52, cw - 0.4, 0.42, name, 19, NAVY, True)
        text(slide, x + 0.22, y0 + 1.04, cw - 0.44, 1.10, body, 12, INK, False, spacing=1.12)
        text(slide, x + 0.22, y0 + 2.36, cw - 0.44, 0.55, tag, 10.5, RED, True, spacing=1.05)

    box(slide, 0.65, 5.30, 12.03, 1.00, ACCENT_PALE, ACCENT_PALE)
    text(slide, 0.95, 5.42, 11.5, 0.35, "共通点：不是加功能，而是补裁判。", 18, ACCENT, True)
    text(slide, 0.95, 5.80, 11.5, 0.35,
         "测试从 39 条增加到 245 条；每个真实失败都留下一条可重复的检查。", 11.5, INK)
    text(slide, 0.65, 6.50, 12.0, 0.3,
         "不是一次成型：先能跑，再让错误更早、更硬地暴露。", 11.5, GRAY)
    footer(slide, 3)


def slide_three(prs):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    header(slide, 4, "证据", "四个案例：分数不高，但失败有证据")

    rows = [
        ("案例", "结果", "说明了什么"),
        ("12V→3.3V 分压", "4.3 / 5 · DRC 0/0 · 审计 88", "简单板能完整走通"),
        ("CR2032 + NE555", "1.9 / 5 · DRC 0/0 · 封装只有 4 焊盘", "“绿”不等于“能用”"),
        ("ESP32-S3 + USB-C", "2.2 / 5 · 38 DRC error / 24 未连接", "原理图过，PCB 不过，判 fail"),
        ("BQ24295 充电", "2.1 / 5 · 选成 BQ24230 · 门禁阻断", "敢在花钱建板前停"),
    ]
    table = slide.shapes.add_table(len(rows), 3, Inches(0.65), Inches(1.78),
                                   Inches(12.03), Inches(3.55)).table
    table.columns[0].width = Inches(2.95)
    table.columns[1].width = Inches(5.55)
    table.columns[2].width = Inches(3.53)
    for r, row in enumerate(rows):
        table.rows[r].height = Inches(0.62 if r else 0.52)
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY if r == 0 else (WHITE if r % 2 else LIGHT)
            cell.margin_left = Inches(0.12)
            cell.margin_right = Inches(0.08)
            cell.margin_top = cell.margin_bottom = Inches(0.04)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            frame = cell.text_frame
            frame.word_wrap = True
            frame.clear()
            para = frame.paragraphs[0]
            para.alignment = PP_ALIGN.LEFT
            run = para.add_run()
            run.text = value
            _set_font(run, 12.5 if r else 12, WHITE if r == 0 else INK, r == 0)
            if c == 1 and r:
                _set_font(run, 11.5, INK, False)

    box(slide, 0.65, 5.58, 12.03, 0.78, NAVY, NAVY)
    text(slide, 0.92, 5.68, 11.5, 0.55,
         "2.6 / 5 第三方评分   |   245 条离线测试   |   13 项演示自检",
         16, WHITE, True, anchor=MSO_ANCHOR.MIDDLE)
    text(slide, 0.65, 6.52, 12.0, 0.3,
         "边界：复杂板仍会失败；不导出 Gerber，不能直接投产。下一步让布局约束闭环、让仿真区分“未验证”。",
         11, GRAY)
    footer(slide, 4)


def main():
    prs = Presentation()
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    slide_one(prs)
    add_flow_slide(prs, page=2, total=4)
    slide_two(prs)
    slide_three(prs)
    prs.save(OUTPUT)
    print(f"wrote {OUTPUT} ({len(prs.slides)} slides)")


if __name__ == "__main__":
    main()
