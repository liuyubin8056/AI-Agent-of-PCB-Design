"""One-page, fully editable flow diagram for the defense deck.

Every element is a native PowerPoint shape or connector: no images, no
SmartArt, no grouped blobs.  The page is laid out as four swimlanes (user,
model agents, deterministic code, KiCad) across five stages, so it can be
edited box by box after generation.

Run directly to produce a standalone one-page deck:

    python docs/course/flow_diagram.py
"""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

FONT = "Microsoft YaHei"
NAVY = RGBColor(17, 32, 46)
INK = RGBColor(34, 48, 63)
GRAY = RGBColor(96, 110, 124)
MUTED = RGBColor(128, 140, 152)
WHITE = RGBColor(255, 255, 255)
LINE = RGBColor(210, 220, 228)
ACCENT = RGBColor(15, 118, 110)
CODE = RGBColor(47, 75, 102)
AMBER = RGBColor(176, 106, 31)
RED = RGBColor(178, 58, 48)

W, H = 13.333, 7.5

# Geometry ---------------------------------------------------------------
LEFT, LABEL_W = 0.36, 0.62
X0, COL_W, GAP = 1.10, 2.30, 0.11
NODE_W = 2.14
COLS = [X0 + index * (COL_W + GAP) for index in range(5)]

STAGE_Y = 1.14
USER_Y, USER_H = 1.44, 0.58
MODEL_Y = 2.12
MODEL_1, MODEL_2 = 2.18, 2.90
CODE_Y = 3.88
CODE_1, CODE_2 = 3.94, 4.66
KICAD_Y = 5.64
KICAD_1, KICAD_2 = 5.70, 6.30
ROW_H = 0.60
KICAD_H = 0.50


def _font(run, size, color, bold=False):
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


def text(slide, x, y, w, h, value, size=10, color=INK, bold=False,
         align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = box.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.vertical_anchor = anchor
    frame.margin_left = frame.margin_right = 0
    frame.margin_top = frame.margin_bottom = 0
    for index, line in enumerate(value.split("\n")):
        para = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        para.alignment = align
        para.line_spacing = 0.95
        run = para.add_run()
        run.text = line
        _font(run, size, color, bold)
    return box


def box(slide, x, y, w, h, fill, border, radius=True, width=0.75):
    shape = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,
        Inches(x), Inches(y), Inches(w), Inches(h),
    )
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.color.rgb = border
    shape.line.width = Pt(width)
    if radius:
        shape.adjustments[0] = 0.07
    try:
        shape.shadow.inherit = False
    except Exception:
        pass
    return shape


def connector(slide, x1, y1, x2, y2, color=INK, width=1.0, dash=False,
              head=True):
    line = slide.shapes.add_connector(
        MSO_CONNECTOR.STRAIGHT,
        Inches(x1), Inches(y1), Inches(x2), Inches(y2),
    )
    line.line.color.rgb = color
    line.line.width = Pt(width)
    ln = line.line._get_or_add_ln()
    if dash:
        dash_el = ln.makeelement(qn("a:prstDash"), {"val": "dash"})
        ln.append(dash_el)
    if head:
        tail = ln.makeelement(
            qn("a:tailEnd"), {"type": "triangle", "w": "med", "len": "med"}
        )
        ln.append(tail)
    return line


def polyline(slide, points, color=INK, width=1.0, dash=False, head=True):
    for index, (start, end) in enumerate(zip(points, points[1:])):
        connector(
            slide, start[0], start[1], end[0], end[1],
            color=color, width=width, dash=dash,
            head=head and index == len(points) - 2,
        )


def lane_label(slide, title, sub, y, height, color):
    box(slide, LEFT, y, LABEL_W, height, color, color, radius=True)
    text(slide, LEFT + 0.03, y + 0.08, LABEL_W - 0.06, height - 0.12,
         f"{title}\n{sub}", 9.2 if height > 0.8 else 8.6, WHITE, True,
         PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)


def node(slide, column, y, height, title, sub, kind, width=NODE_W):
    x = COLS[column] + (COL_W - width) / 2
    palette = {
        "user": (NAVY, NAVY, WHITE, RGBColor(214, 224, 232)),
        "model": (RGBColor(232, 244, 241), ACCENT,
                  RGBColor(11, 79, 71), RGBColor(60, 90, 86)),
        "code": (RGBColor(237, 243, 249), CODE,
                 RGBColor(30, 58, 82), RGBColor(74, 97, 118)),
        "kicad": (RGBColor(253, 243, 227), AMBER,
                  RGBColor(122, 74, 18), RGBColor(122, 90, 50)),
    }
    fill, border, title_color, sub_color = palette[kind]
    shape = box(slide, x, y, width, height, fill, border)
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_left = frame.margin_right = Inches(0.045)
    frame.margin_top = frame.margin_bottom = Inches(0.02)
    p0 = frame.paragraphs[0]
    p0.alignment = PP_ALIGN.CENTER
    p0.line_spacing = 0.94
    run = p0.add_run()
    run.text = title
    _font(run, 8.5 if len(title) <= 18 else 7.9, title_color, True)
    p1 = frame.add_paragraph()
    p1.alignment = PP_ALIGN.CENTER
    p1.line_spacing = 0.94
    run = p1.add_run()
    run.text = sub
    _font(run, 6.8 if height < 0.9 else 7.2, sub_color, False)
    return shape


def stage_header(slide, column, text_value):
    text(slide, COLS[column], STAGE_Y, COL_W, 0.22, text_value, 9.2,
         ACCENT, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)


def add_flow_slide(prs, page=2, total=4):
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    text(slide, 0.55, 0.25, 8.0, 0.24,
         "全流程 · 一次 run 的完整交互", 10.5, ACCENT, True)
    text(slide, 0.55, 0.50, 11.9, 0.48,
         "从一句话到可验证的板：每一层只做自己能被验证的事", 24, NAVY, True)
    text(slide, 0.55, 0.96, 11.9, 0.22,
         "工作前先对话确认需求；实线是交接/通过，红色虚线是失败回退，蓝色虚线是用户确认。",
         9.0, GRAY)
    text(slide, 12.22, 0.30, 0.55, 0.22, f"{page:02d}", 10.5, MUTED, True,
         PP_ALIGN.RIGHT)

    # Lane backgrounds
    for y, height, fill in [
        (USER_Y, USER_H, RGBColor(250, 251, 252)),
        (MODEL_Y, 1.72, RGBColor(245, 250, 249)),
        (CODE_Y, 1.72, RGBColor(246, 249, 252)),
        (KICAD_Y, 1.18, RGBColor(254, 250, 243)),
    ]:
        box(slide, 1.04, y, 12.02, height, fill, fill, radius=False)

    lane_label(slide, "用户", "定目标", USER_Y, USER_H, NAVY)
    lane_label(slide, "模型", "多 Agent", MODEL_Y, 1.72, ACCENT)
    lane_label(slide, "代码", "确定性", CODE_Y, 1.72, CODE)
    lane_label(slide, "KiCad", "电气真值", KICAD_Y, 1.18, AMBER)

    for index, label in enumerate(
        ["① 需求与澄清", "② 计划与评审", "③ 原理图与网表", "④ PCB 与审计", "⑤ 交付与验收"]
    ):
        stage_header(slide, index, label)

    # Arrows first, nodes on top, so connectors terminate cleanly under boxes.
    # Conversation + confirmation of the brief.
    connector(slide, 2.17, USER_Y + USER_H, 2.17, MODEL_1, INK, 1.1)
    connector(slide, 1.54, MODEL_1, 1.54, USER_Y + USER_H, CODE, 0.9, dash=True)
    connector(slide, 2.17, MODEL_1 + ROW_H, 2.17, MODEL_2, INK, 1.1)
    polyline(slide, [(3.28, MODEL_2 + 0.30), (3.44, MODEL_2 + 0.30),
                     (3.44, 2.10), (4.66, 2.10), (4.66, USER_Y + USER_H)],
             CODE, 0.9, dash=True)
    connector(slide, 4.66, USER_Y + USER_H, 4.66, MODEL_1, INK, 1.1)
    connector(slide, 4.66, MODEL_1 + ROW_H, 4.66, MODEL_2, INK, 1.1)

    # Plan -> independent review -> IR design.
    polyline(slide, [(5.73, MODEL_2 + 0.30), (5.92, MODEL_1 + 0.30)],
             INK, 1.1)
    polyline(slide, [(8.14, MODEL_1 + 0.30), (8.18, MODEL_1 + 0.30),
                     (8.18, CODE_1 + 0.30), (8.14, CODE_1 + 0.30)], INK, 1.1)
    connector(slide, 7.06, CODE_1 + ROW_H, 7.06, CODE_2, INK, 1.1)
    connector(slide, 7.06, CODE_2 + ROW_H, 7.06, KICAD_1, INK, 1.1)
    connector(slide, 7.06, KICAD_1 + KICAD_H, 7.06, KICAD_2, INK, 1.0)
    polyline(slide, [(8.14, KICAD_2 + 0.25), (8.22, KICAD_2 + 0.25),
                     (8.22, CODE_2 + 0.30), (8.14, CODE_2 + 0.30)],
             INK, 1.0)
    polyline(slide, [(6.00, CODE_2 + 0.30), (5.86, CODE_2 + 0.30),
                     (5.86, MODEL_2 + 0.30), (6.00, MODEL_2 + 0.30)],
             RED, 1.0, dash=True)
    connector(slide, 7.06, MODEL_2, 7.06, MODEL_1 + ROW_H, RED, 1.0, dash=True)

    # Pass to PCB, DRC, audit, review.
    polyline(slide, [(8.14, CODE_2 + 0.30), (8.41, CODE_1 + 0.30)], INK, 1.1)
    # DRC feeds the audit; the built board goes to DRC.
    connector(slide, 9.48, KICAD_1, 9.48, CODE_2 + ROW_H, INK, 1.0)
    polyline(slide, [(10.55, CODE_1 + 0.14), (10.62, CODE_1 + 0.14),
                     (10.62, KICAD_1 + 0.25), (10.55, KICAD_1 + 0.25)],
             INK, 1.0)
    connector(slide, 10.55, CODE_1 + 0.44, 10.82, CODE_1 + 0.44, INK, 1.0)
    polyline(slide, [(8.41, CODE_2 + 0.30), (8.30, CODE_2 + 0.30),
                     (8.30, MODEL_1 + 0.30), (8.41, MODEL_1 + 0.30)],
             INK, 1.0)

    # Deliverables and final verdict.
    connector(slide, 10.55, CODE_2 + 0.30, 10.82, CODE_2 + 0.30, INK, 1.0)
    connector(slide, 10.55, MODEL_1 + 0.30, 10.82, MODEL_1 + 0.30, INK, 1.0)
    connector(slide, 10.82, CODE_1 + 0.11, 10.55, MODEL_2 + 0.48, INK, 1.0)
    connector(slide, 10.55, MODEL_2 + 0.30, 10.82, MODEL_2 + 0.30, INK, 1.0)
    connector(slide, 11.88, MODEL_1, 11.88, USER_Y + USER_H, INK, 1.1)

    # Nodes -----------------------------------------------------------------
    node(slide, 0, USER_Y, USER_H, "用户目标", "功能 / 接口 / 验收", "user")
    node(slide, 1, USER_Y, USER_H, "确认设计简报", "只确认范围与验收", "user")
    node(slide, 4, USER_Y, USER_H, "验收 / 下载", "报告 / 网表 / BOM / 预览", "user")

    node(slide, 0, MODEL_1, ROW_H, "需求澄清 Agent", "多轮追问，不替用户假设", "model")
    node(slide, 0, MODEL_2, ROW_H, "设计简报", "范围 / 电源 / 接口 / 验收点", "model")
    node(slide, 1, MODEL_1, ROW_H, "计划 Agent", "功能块 / 选型 / 电源轨", "model")
    node(slide, 1, MODEL_2, ROW_H, "计划评审 Agent", "P1xx：冲突 / 缺件 / 余量", "model")
    node(slide, 2, MODEL_1, ROW_H, "设计 Agent → IR", "选型 / 连接 / 布局关系", "model")
    node(slide, 2, MODEL_2, ROW_H, "修复 Agent", "只改根因，不删证据", "model")
    node(slide, 3, MODEL_1, ROW_H, "PCB 审查 Agent", "DRC + 审计 finding", "model")
    node(slide, 3, MODEL_2, ROW_H, "视觉审查 Agent", "渲染图：极性 / 标注 / 遮挡", "model")
    node(slide, 4, MODEL_1, 1.32, "最终判定",
         "pass / warning /\nincomplete / fail", "model")

    node(slide, 0, CODE_1, 1.32, "design_brief.py / clarify.py",
         "多轮追问 → 简报\n范围 / 接口 / 验收", "code")
    node(slide, 1, CODE_1, 1.32, "planner.py / prompts.py",
         "PLAN / CRITIC\nREPAIR / MODIFY 提示词", "code")
    node(slide, 2, CODE_1, ROW_H, "schema.py → emitter.py", "校验后发射 .kicad_sch", "code")
    node(slide, 2, CODE_2, ROW_H, "validate.py", "网表逐引脚 V040 / V041", "code")
    node(slide, 3, CODE_1, ROW_H, "pre-PCB gate → pcb.py", "FOOTPRINT-001 后建板", "code")
    node(slide, 3, CODE_2, ROW_H, "pcb_audit.py", "courtyard / 焊盘 / keepout", "code")
    node(slide, 4, CODE_1, ROW_H, "render.py", "PDF / SVG / PNG", "code")
    node(slide, 4, CODE_2, ROW_H, "html.py / runstore.py", "preview.html / manifest", "code")

    node(slide, 0, KICAD_1, KICAD_H, "KiCad 符号 / 封装库", "lib_id、pad 可解析", "kicad")
    node(slide, 1, KICAD_1, KICAD_H, "符号目录", "选型时可检索", "kicad")
    node(slide, 2, KICAD_1, KICAD_H, "ERC", "电源 / 驱动 / 悬空", "kicad")
    node(slide, 2, KICAD_2, KICAD_H, "网表导出", "kicad-cli 给真值", "kicad")
    node(slide, 3, KICAD_1, KICAD_H, "DRC", "间距 / 连接 / 板边", "kicad")
    node(slide, 3, KICAD_2, KICAD_H, "仿真", "ngspice 行为契约", "kicad")
    node(slide, 4, KICAD_1, KICAD_H, "导出", "PDF / SVG / PNG", "kicad")
    node(slide, 4, KICAD_2, KICAD_H, "BOM", "物料 + 封装", "kicad")

    # Small annotations on the arrows.
    text(slide, 5.92, 3.56, 1.02, 0.18, "网表不一致", 6.4, RED, True)
    text(slide, 7.16, 5.42, 0.78, 0.18, "电气真值", 6.4, AMBER, True)

    # Legend + footer.
    text(slide, 0.55, 6.86, 5.8, 0.2,
         "实线：交接 / 通过    红色虚线：失败回退    蓝色虚线：追问 / 确认", 7.4, GRAY)
    text(slide, 0.55, 7.16, 9.5, 0.2,
         "KiCad-PCB-Agent · 全部为可编辑形状 · 可直接改字、挪框、加箭头", 7.8, MUTED)
    text(slide, 12.1, 7.16, 0.72, 0.2, f"{page} / {total}", 7.8, MUTED,
         False, PP_ALIGN.RIGHT)
    return slide


def main():
    prs = Presentation()
    prs.slide_width = Inches(W)
    prs.slide_height = Inches(H)
    add_flow_slide(prs, page=1, total=1)
    output = Path(__file__).resolve().parent / "defense-flow.pptx"
    prs.save(output)
    print(f"wrote {output} (1 slide)")


if __name__ == "__main__":
    main()
