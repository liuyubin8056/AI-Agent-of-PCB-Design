"""Build the Chinese defense slides with python-pptx."""

from pathlib import Path

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "docs" / "course" / "defense-slides.pptx"
FONT = "Microsoft YaHei"
NAVY = RGBColor(15, 27, 45)
INK = RGBColor(32, 48, 65)
TEAL = RGBColor(35, 169, 157)
PALE = RGBColor(235, 244, 246)
AMBER = RGBColor(225, 153, 43)
RED = RGBColor(194, 77, 70)
WHITE = RGBColor(255, 255, 255)
GRAY = RGBColor(97, 112, 126)


def _box(slide, x, y, width, height, fill, *, radius=True):
    shape = slide.shapes.add_shape(
        MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE,
        Inches(x),
        Inches(y),
        Inches(width),
        Inches(height),
    )
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.color.rgb = fill
    return shape


def _text(
    slide,
    x,
    y,
    width,
    height,
    value,
    size=20,
    color=INK,
    bold=False,
    align=None,
):
    shape = slide.shapes.add_textbox(
        Inches(x), Inches(y), Inches(width), Inches(height)
    )
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = True
    frame.margin_left = Inches(0.06)
    frame.margin_right = Inches(0.06)
    frame.margin_top = Inches(0.03)
    frame.margin_bottom = Inches(0.03)
    for index, line in enumerate(value.split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.font.name = FONT
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = color
        paragraph.space_after = Pt(8)
        if align is not None:
            paragraph.alignment = align
    return shape


def _base_slide(deck, title, number):
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = WHITE
    _box(slide, 0, 0, 13.333, 0.88, NAVY, radius=False)
    _text(slide, 0.48, 0.12, 11.9, 0.6, title, 26, WHITE, True)
    _text(slide, 12.35, 7.08, 0.55, 0.25, f"{number:02d}", 10, GRAY, align=PP_ALIGN.RIGHT)
    return slide


def _card(slide, x, y, width, height, heading, body, accent=TEAL, body_size=17):
    _box(slide, x, y, width, height, PALE)
    _box(slide, x, y, 0.09, height, accent, radius=False)
    _text(slide, x + 0.24, y + 0.18, width - 0.45, 0.42, heading, 20, NAVY, True)
    _text(slide, x + 0.24, y + 0.76, width - 0.46, height - 0.9, body, body_size)


def build():
    deck = Presentation()
    deck.slide_width = Inches(13.333)
    deck.slide_height = Inches(7.5)

    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = NAVY
    _box(slide, 0.7, 1.25, 0.16, 4.65, TEAL, radius=False)
    _text(slide, 1.2, 1.4, 10.8, 1.45, "AI Agent 电路板设计", 36, WHITE, True)
    _text(slide, 1.22, 2.85, 10.5, 0.8, "自然语言生成可验证的 KiCad 原理图", 26, RGBColor(172, 224, 219), True)
    _text(slide, 1.22, 4.25, 9.9, 0.95, "kicad_pcb_agent  ·  阶段报告与答辩", 19, WHITE)
    _text(slide, 1.22, 6.35, 9.9, 0.4, "2026-12-04  |  核心原理图路线", 14, RGBColor(185, 198, 211))

    slide = _base_slide(deck, "问题、目标与范围", 2)
    _card(slide, 0.6, 1.35, 5.9, 4.95, "要解决的问题",
          "输入：一句自然语言电路需求\n输出：元件、引脚级网表、KiCad 原理图与 BOM\n\n关键：让设计可追溯、可检查，并能用固定输入回归。")
    _card(slide, 6.8, 1.35, 5.9, 4.95, "本阶段边界",
          "已验证：原理图生成、网表回读、ERC 与网页交付接口\n\n尚未实现：PCB 生成、PCB 布局布线、PCB DRC 闭环\n\n真实 LLM 端到端需在现场配置服务后演示。", AMBER)

    slide = _base_slide(deck, "系统主线：模型负责电路，程序负责证据", 3)
    steps = [
        ("自然语言", "需求与约束"),
        ("LLM", "Plan / IR JSON"),
        ("确定性检查", "schema / 引脚 / 电气"),
        ("KiCad 发射", "布局 / 布线 / 原理图"),
        ("验证与交付", "网表 / ERC / 网页"),
    ]
    for index, (heading, body) in enumerate(steps):
        x = 0.45 + index * 2.58
        _card(slide, x, 2.0, 2.25, 2.65, heading, body, TEAL if index < 4 else AMBER, 16)
        if index < len(steps) - 1:
            arrow = slide.shapes.add_shape(
                MSO_SHAPE.CHEVRON, Inches(x + 2.3), Inches(3.0), Inches(0.28), Inches(0.42)
            )
            arrow.fill.solid()
            arrow.fill.fore_color.rgb = GRAY
            arrow.line.color.rgb = GRAY
    _text(slide, 0.75, 5.35, 11.9, 0.85,
          "LLM 不输出坐标或 S-expression。候选原理图必须先通过导出网表的逐网比对，才能按几何分数取优。",
          18, NAVY, True, PP_ALIGN.CENTER)

    slide = _base_slide(deck, "正确性门禁：电气错误不能被美观分数掩盖", 4)
    _card(slide, 0.65, 1.35, 5.9, 4.95, "阻塞式检查",
          "• IR schema 与符号引脚验证\n• KiCad 网表回读：逐网比较预期连接\n• KiCad ERC：电气规则错误\n• 阻塞式网表审查\n\n任一确定性错误 → status=fail", RED)
    _card(slide, 6.8, 1.35, 5.9, 4.95, "建议式检查",
          "• 视觉审查只提排版建议\n• 视觉调用失败降级为 warning\n• 有建议 → warning\n• 必需审查缺失 → incomplete\n\n视觉建议不能覆盖确定性失败。", AMBER)

    slide = _base_slide(deck, "固定 IR 回归：不依赖模型再次抽样", 5)
    rows = [
        ("LED", "单 pin 电源网、串联限流", "发射 / ERC / 网表回归"),
        ("NE555", "定时 RC、pin name、电源连接器", "0 网表 mismatch；0 ERC error"),
        ("历史加法器", "74HC86/74HC00 多 unit；2/3/4-pin 接头", "0 mismatch；0 ERC error"),
        ("74LS08", "双 unit 与多针连接器", "网表逐网比对通过"),
    ]
    for index, (name, coverage, result) in enumerate(rows):
        y = 1.35 + index * 1.05
        _box(slide, 0.65, y, 12.0, 0.86, PALE)
        _text(slide, 0.88, y + 0.12, 2.0, 0.55, name, 18, NAVY, True)
        _text(slide, 2.7, y + 0.12, 5.7, 0.58, coverage, 15)
        _text(slide, 8.55, y + 0.12, 3.8, 0.58, result, 15, TEAL, True)
    _text(slide, 0.9, 5.75, 11.6, 0.55,
          "完整测试集：39 tests OK；KiCad CLI 实际导出网表并运行 ERC。",
          19, NAVY, True, PP_ALIGN.CENTER)

    slide = _base_slide(deck, "失败案例：加法器网表短路", 6)
    _card(slide, 0.65, 1.35, 5.9, 4.95, "根因（几何）",
          "• J1 GND stub 与 R1 信号 stub 相交\n• Router 可从被占用端点出发\n• 电源线未完整成为障碍\n• 不同电源网可能错误共用 bus", RED)
    _card(slide, 6.8, 1.35, 5.9, 4.95, "修复与证据",
          "• 分网 pin stub 冲突检查与长度调整\n• 电源支线纳入 router 障碍\n• 仅同一电源网汇入 bus\n• 固定历史 IR 重发射：0 mismatch、0 ERC error")

    slide = _base_slide(deck, "网页交付：会话、原理图与修改闭环", 7)
    _card(slide, 0.65, 1.35, 5.9, 4.95, "使用者流程",
          "新建会话 → 输入需求 → 看实时日志与报告\n→ 打开 schematic.kicad_sch\n→ 提交修改指令 → 检查新 run 与父 run 关联")
    _card(slide, 6.8, 1.35, 5.9, 4.95, "本次已验证",
          "HTTP job、运行列表、报告与 schematic 文件路由\n/api/open 路径和系统打开请求\n/api/modify 父运行和指令传递\n\n使用固定 LED IR；不代表真实 LLM 生成已完成。", AMBER, 16)

    slide = _base_slide(deck, "交付状态与下一步", 8)
    _card(slide, 0.65, 1.35, 5.9, 4.95, "目前可信的证据",
          "39 项自动化测试全绿\nLED / NE555 / 加法器固定 IR\n网表回读与 ERC 本机验证\n网页 API 离线交付测试\n视觉审查已降级为 warning 建议")
    _card(slide, 6.8, 1.35, 5.9, 4.95, "按顺序推进",
          "1. 改善加法器接口通道与留白\n2. 配置 LLM，跑真实端到端并留 trace\n3. 现场打开 KiCad，演示修改指令\n4. 原理图稳定后再做 PCB 与 DRC\n\n不宣称尚未实现的 PCB 功能。", AMBER, 16)

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    deck.save(OUTPUT)
    print(f"Generated {OUTPUT.name}: {len(deck.slides)} slides, {OUTPUT.stat().st_size} bytes")


if __name__ == "__main__":
    build()
