"""One-page, fully editable flow diagram for the defense deck.

The diagram keeps the swimlane idea (five stages across, four layers down) but
shows fewer, larger nodes: one block per layer per stage, with the actual agent
roles named in the model lane.  Every element is a native PowerPoint shape or
connector, so the page can be edited box by box.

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
LEFT, LABEL_W = 0.42, 0.62
X0, COL_W, GAP = 1.12, 2.17, 0.18
NODE_W = 2.01
COLS = [X0 + index * (COL_W + GAP) for index in range(5)]

STAGE_Y = 1.46
USER_Y, USER_H = 1.82, 0.50
MODEL_Y, MODEL_H = 2.42, 1.22
CODE_Y, CODE_H = 3.94, 1.24
KICAD_Y, KICAD_H = 5.46, 1.06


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
        para.line_spacing = 0.96
        para.space_before = Pt(0)
        para.space_after = Pt(0)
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
              head=True, tail=False):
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
    if tail:
        ln.append(ln.makeelement(
            qn("a:headEnd"), {"type": "triangle", "w": "med", "len": "med"}
        ))
    if head:
        ln.append(ln.makeelement(
            qn("a:tailEnd"), {"type": "triangle", "w": "med", "len": "med"}
        ))
    return line


def lane_label(slide, title, sub, y, height, color):
    box(slide, LEFT, y, LABEL_W, height, color, color, radius=True)
    text(slide, LEFT + 0.03, y + 0.06, LABEL_W - 0.06, height - 0.10,
         f"{title}\n{sub}", 9.0, WHITE, True,
         PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)


def node(slide, column, y, height, title, sub, kind, alert=None):
    x = COLS[column] + (COL_W - NODE_W) / 2
    palette = {
        "user": (NAVY, NAVY, WHITE, RGBColor(214, 224, 232)),
        "model": (RGBColor(232, 244, 241), ACCENT,
                  RGBColor(11, 79, 71), RGBColor(55, 88, 84)),
        "code": (RGBColor(237, 243, 249), CODE,
                 RGBColor(28, 55, 78), RGBColor(70, 94, 114)),
        "kicad": (RGBColor(253, 243, 227), AMBER,
                  RGBColor(122, 74, 18), RGBColor(118, 88, 50)),
    }
    fill, border, title_color, sub_color = palette[kind]
    shape = box(slide, x, y, NODE_W, height, fill, border)
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    frame.margin_left = frame.margin_right = Inches(0.06)
    frame.margin_top = frame.margin_bottom = Inches(0.03)
    p0 = frame.paragraphs[0]
    p0.alignment = PP_ALIGN.CENTER
    p0.line_spacing = 0.92
    p0.space_before = Pt(0)
    p0.space_after = Pt(0)
    run = p0.add_run()
    run.text = title
    _font(run, 10.2 if len(title) <= 18 else 9.4, title_color, True)
    p1 = frame.add_paragraph()
    p1.alignment = PP_ALIGN.CENTER
    p1.line_spacing = 0.94
    p1.space_before = Pt(1)
    p1.space_after = Pt(0)
    run = p1.add_run()
    run.text = sub
    _font(run, 8.2, sub_color, False)
    if alert:
        p2 = frame.add_paragraph()
        p2.alignment = PP_ALIGN.CENTER
        p2.line_spacing = 0.94
        p2.space_before = Pt(1)
        p2.space_after = Pt(0)
        run = p2.add_run()
        run.text = alert
        _font(run, 8.2, RED, True)
    return shape


def stage_header(slide, column, label):
    text(slide, COLS[column], STAGE_Y, COL_W, 0.25, label, 10.2,
         ACCENT, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)


def add_flow_slide(prs, page=2, total=6):
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    text(slide, 0.58, 0.24, 8.0, 0.24,
         "一次 run · 五个阶段，四层分工", 10.5, ACCENT, True)
    text(slide, 0.58, 0.50, 12.1, 0.50,
         "谁做、谁检查、什么时候停", 25, NAVY, True)
    text(slide, 0.58, 1.08, 12.1, 0.30,
         "横向是阶段，纵向是分工；模型只做判断，代码和 KiCad 才改状态。",
         9.6, GRAY)
    text(slide, 12.18, 0.28, 0.55, 0.22, f"{page:02d}", 10.5, MUTED, True,
         PP_ALIGN.RIGHT)

    # Lane backgrounds.
    for y, height, fill in [
        (USER_Y - 0.04, USER_H + 0.08, RGBColor(250, 251, 252)),
        (MODEL_Y - 0.04, MODEL_H + 0.08, RGBColor(245, 250, 249)),
        (CODE_Y - 0.04, CODE_H + 0.08, RGBColor(246, 249, 252)),
        (KICAD_Y - 0.04, KICAD_H + 0.08, RGBColor(254, 250, 243)),
    ]:
        box(slide, 1.08, y, 11.63, height, fill, fill, radius=False)

    lane_label(slide, "用户", "定目标", USER_Y, USER_H, NAVY)
    lane_label(slide, "模型", "多 Agent", MODEL_Y, MODEL_H, ACCENT)
    lane_label(slide, "代码", "确定性", CODE_Y, CODE_H, CODE)
    lane_label(slide, "KiCad", "电气真值", KICAD_Y, KICAD_H, AMBER)

    headers = ["① 需求澄清", "② 计划评审", "③ 原理图 / 网表",
               "④ PCB / 审计", "⑤ 交付"]
    for index, label in enumerate(headers):
        stage_header(slide, index, label)
        if index < 4:
            text(slide, COLS[index] + COL_W, STAGE_Y + 0.02, GAP, 0.20,
                 "→", 9, MUTED, True, PP_ALIGN.CENTER, MSO_ANCHOR.MIDDLE)

    # Arrows first, boxes on top.
    cx = [COLS[i] + COL_W / 2 for i in range(5)]
    connector(slide, cx[0], USER_Y + USER_H, cx[0], MODEL_Y, INK, 1.1)
    connector(slide, cx[1], USER_Y + USER_H, cx[1], MODEL_Y, INK, 1.1)
    connector(slide, cx[0], MODEL_Y + MODEL_H, cx[0], CODE_Y, INK, 1.1)
    connector(slide, cx[1], MODEL_Y + MODEL_H, cx[1], CODE_Y, INK, 1.1)
    connector(slide, cx[2] - 0.26, MODEL_Y + MODEL_H, cx[2] - 0.26, CODE_Y,
              INK, 1.0)
    connector(slide, cx[2] + 0.26, CODE_Y, cx[2] + 0.26, MODEL_Y + MODEL_H,
              INK, 1.0)
    connector(slide, cx[2], CODE_Y + CODE_H, cx[2], KICAD_Y, INK, 1.0)

    # Two-way link: build/audit below, truth back up.
    connector(slide, cx[3] - 0.28, CODE_Y + CODE_H, cx[3] - 0.28, KICAD_Y,
              INK, 1.0)
    connector(slide, cx[3] + 0.28, KICAD_Y, cx[3] + 0.28, CODE_Y + CODE_H,
              INK, 1.0)
    connector(slide, cx[4], CODE_Y + CODE_H, cx[4], KICAD_Y, INK, 1.0)

    # Final verdict up to the user; audit findings up to the PCB reviewer.
    connector(slide, cx[4], CODE_Y, cx[4], USER_Y + USER_H, INK, 1.2)
    connector(slide, cx[3] + 0.46, CODE_Y, cx[3] + 0.46,
              MODEL_Y + MODEL_H, INK, 0.9)

    # Nodes: user -------------------------------------------------------
    node(slide, 0, USER_Y, USER_H, "定目标", "功能 / 接口 / 验收", "user")
    node(slide, 1, USER_Y, USER_H, "确认设计简报", "只确认范围与验收", "user")
    node(slide, 4, USER_Y, USER_H, "验收 / 下载", "报告 / 网表 / BOM / 预览", "user")

    # Nodes: model ------------------------------------------------------
    node(slide, 0, MODEL_Y, MODEL_H, "需求澄清 Agent",
         "多轮追问\n不替用户假设", "model")
    node(slide, 1, MODEL_Y, MODEL_H, "计划 Agent\n→ 计划评审 Agent",
         "功能块 / 选型 / 电源轨\nP1xx：冲突 / 缺件 / 余量", "model")
    node(slide, 2, MODEL_Y, MODEL_H, "设计 Agent → IR\n原理图评审 Agent",
         "选型 / 连接 / 布局关系\n评审只看网表，不信设计过程", "model",
         alert="不过 → 修复 Agent 改根因")
    node(slide, 3, MODEL_Y, MODEL_H, "PCB 评审 Agent",
         "DRC + 审计 finding\n视觉审查 Agent 只提建议", "model")

    # Nodes: deterministic code ----------------------------------------
    node(slide, 0, CODE_Y, CODE_H, "整理并校验设计简报",
         "范围 / 接口 / 验收\nJSON 结构与缺项", "code")
    node(slide, 1, CODE_Y, CODE_H, "计划结构校验",
         "JSON 修正与重试\n失败停在画图前", "code")
    node(slide, 2, CODE_Y, CODE_H, "编译原理图 + 逐脚比对",
         "符号 / 坐标 / 连接\nV040 / V041 网表真值", "code",
         alert="不一致 → 修复")
    node(slide, 3, CODE_Y, CODE_H, "门禁 → 建板 → 几何审计",
         "缺脚 / 焊盘先阻断\ncourtyard / 间距 / keepout", "code",
         alert="P0 fail → 不出板")
    node(slide, 4, CODE_Y, CODE_H, "四态判定 + 渲染报告",
         "pass / warning\nincomplete / fail", "code")

    # Nodes: KiCad ------------------------------------------------------
    node(slide, 0, KICAD_Y, KICAD_H, "符号 / 封装库",
         "lib_id、pad 可解析", "kicad")
    node(slide, 1, KICAD_Y, KICAD_H, "符号目录",
         "选型时可检索", "kicad")
    node(slide, 2, KICAD_Y, KICAD_H, "ERC + 网表导出",
         "kicad-cli 给电气真值", "kicad")
    node(slide, 3, KICAD_Y, KICAD_H, "DRC + ngspice",
         "间距 / 连接 / 板边\n行为契约", "kicad")
    node(slide, 4, KICAD_Y, KICAD_H, "PDF / BOM",
         "图 + 物料 + 封装", "kicad")

    # Small annotations on the truth arrows.
    text(slide, 7.24, 3.66, 0.50, 0.18, "网表", 8.2, INK, True)
    text(slide, 6.98, 5.22, 0.52, 0.18, "真值", 8.2, AMBER, True)
    text(slide, 8.72, 5.20, 0.52, 0.18, "回读", 8.2, INK, True)

    # Legend + footer.
    text(slide, 0.58, 6.82, 7.8, 0.20,
         "实线：交接 / 通过    红色文字：失败动作    空白：该层不参与此阶段",
         8.0, GRAY)
    text(slide, 0.58, 7.05, 9.8, 0.20,
         "KiCad-PCB-Agent · 全部为可编辑形状 · 可改字、挪框、加箭头",
         7.8, MUTED)
    text(slide, 12.05, 7.05, 0.72, 0.20, f"{page} / {total}", 7.8, MUTED,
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
