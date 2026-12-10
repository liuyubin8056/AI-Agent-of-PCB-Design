"""Prompt construction: retrieval-augmented symbol catalog and review prompts.

The designer only ever sees the JSON contract plus authoritative pin tables.
The reviewer runs in a separate call with its own context and gets the same
pin tables as ground truth, so it can catch invented pins.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .config import KNOWLEDGE_DIR
from .kicadlib import SymbolLibrary, SymbolInfo

# Chinese/English concept -> library search terms.
CONCEPTS: dict[str, list[str]] = {
    "电阻": ["R"],
    "限流": ["R"],
    "电容": ["C"],
    "去耦": ["C"],
    "滤波": ["C"],
    "发光二极管": ["LED"],
    "指示灯": ["LED"],
    "灯": ["LED"],
    "二极管": ["D"],
    "三极管": ["Q_NPN", "Q_PNP"],
    "场效应管": ["Q_NMOS", "Q_PMOS"],
    "按键": ["SW_Push", "SW_SPST"],
    "按钮": ["SW_Push"],
    "开关": ["SW"],
    "晶振": ["Crystal"],
    "晶体": ["Crystal"],
    "方波": ["NE555", "Timer"],
    "振荡": ["NE555", "Timer"],
    "发生器": ["NE555", "Timer"],
    "频率": ["NE555", "R_Potentiometer"],
    "占空比": ["NE555", "R_Potentiometer"],
    "幅值": ["R_Potentiometer"],
    "可调": ["R_Potentiometer"],
    "电位器": ["R_Potentiometer"],
    "稳压": ["Regulator_Linear", "AMS1117"],
    "电源": ["Regulator_Linear", "Connector"],
    "连接器": ["Conn_01x02", "Conn_01x03", "Conn_01x04", "Conn_01x06", "Connector"],
    "接口": ["Conn_01x02", "Conn_01x03", "Conn_01x04"],
    "端子": ["Conn_01x02", "Conn_01x03"],
    "排针": ["Conn_01x02", "Conn_01x03", "Conn_01x04", "Connector"],
    "输入": ["Conn_01x02", "Conn_01x03"],
    "输出": ["Conn_01x02", "Conn_01x03"],
    "供电": ["Conn_01x02", "Regulator_Linear"],
    "插头": ["Conn_01x02"],
    "单片机": ["ATmega328", "MCU"],
    "微控制器": ["MCU"],
    "芯片": ["MCU", "Timer", "Amplifier"],
    "555": ["NE555", "Timer"],
    "定时器": ["Timer"],
    "运放": ["Amplifier_Operational"],
    "比较器": ["Comparator"],
    "电机": ["Motor"],
    "继电器": ["Relay"],
    "保险丝": ["Fuse"],
    "电感": ["L"],
    "蜂鸣器": ["Buzzer"],
    "传感器": ["Sensor"],
    "电池": ["Battery"],
    "喇叭": ["Speaker"],
    "门电路": ["74HC", "74LS", "74xx"],
    "逻辑门": ["74HC", "74LS", "74xx"],
    "逻辑": ["74HC", "74LS"],
    "数字电路": ["74HC", "74LS"],
    "与门": ["74LS08", "74HC08"],
    "或门": ["74LS32", "74HC32"],
    "非门": ["74HC04", "74LS04"],
    "异或": ["74HC86", "74LS86"],
    "同或": ["74HC86"],
    "与非门": ["74HC00", "74LS00"],
    "或非门": ["74HC02", "74LS02"],
    "加法器": ["74LS283", "74HC283", "74HC86", "74LS08", "74LS32"],
    "全加器": ["74LS283", "74HC86", "74LS08", "74LS32"],
    "半加器": ["74HC86", "74LS08"],
    "触发器": ["74HC74", "74LS74"],
    "d触发器": ["74HC74"],
    "计数器": ["74HC193", "74HC161"],
    "寄存器": ["74HC273", "74HC374"],
    "译码器": ["74HC138"],
    "缓冲器": ["74HC244", "74HC245"],
    # --- MCU / display / sensor families (named parts must be reachable) ---
    "esp32": ["MCU_Espressif:ESP32-S3", "RF_Module:ESP32-S3-WROOM-1", "RF_Module:ESP32-S3-MINI-1"],
    "esp8266": ["RF_Module:ESP8266"],
    "stm32": ["MCU_ST_STM32"],
    "arduino": ["MCU_Microchip_ATmega"],
    "oled": ["Display_Graphic:OLED-128O064D", "Display_Graphic:ER_OLEDM0.91_1x-I2C"],
    "显示屏": ["OLED-128O064D", "ER_OLEDM0.91"],
    "液晶": ["LCD"],
    "温度传感器": ["Sensor_Temperature:LM75B", "Sensor_Temperature:DS18B20", "SHT3", "BME280"],
    "温度": ["LM75", "DS18B20"],
    "湿度": ["SHT3", "BME280"],
    "气压": ["BMP280", "BME280"],
    "加速度": ["MPU-6050"],
    "陀螺仪": ["MPU-6050"],
    "传感器模块": ["Sensor"],
    "i2c": ["PCF8574", "OLED", "LM75"],
    # --- battery charging / power path ---
    # The library does ship charger ICs, but no keyword ever reached them: a
    # "Li-ion charging board" request came back with bare connectors.  BQ2407x
    # are resistor-set ~1A chargers with power path; BQ25895 is the I2C charger
    # with power path and the closest stock sibling of an absent BQ24295.
    "充电": [
        "Battery_Management:BQ24075RGT",
        "Battery_Management:BQ24072RGT",
        "Battery_Management:BQ25895RTW",
        "bq2407",
    ],
    "锂电": ["Battery_Management:BQ24075RGT", "Battery_Management:BQ24072RGT"],
    "锂离子": ["Battery_Management:BQ24075RGT", "Battery_Management:BQ25895RTW"],
    "电源路径": ["Battery_Management:BQ25895RTW", "Battery_Management:BQ24075RGT"],
    "电池管理": ["battery_management", "bq24"],
    # USB input and a fixed 3.3V rail: an adjustable LDO is not the "stable
    # 3.3V" a request asks for, and a 5V USB board needs a USB receptacle.
    "usb": ["usb_c_receptacle", "usb_a", "usb3_b_micro"],
    "3.3v": ["ams1117-3.3", "ld1117s33", "ap2112k-3.3"],
}

DEFAULT_IDS = [
    "Device:R",
    "Device:C",
    "Device:LED",
    "Device:D",
    "Device:Q_NPN_BCE",
    "Device:Crystal",
    "Device:SW_Push",
    "Connector_Generic:Conn_01x02",
    "Connector_Generic:Conn_01x03",
    "Connector_Generic:Conn_01x04",
    "power:GND",
    "power:+5V",
    "power:+3V3",
]

# Device families whose absence makes an otherwise-buildable board wrong.
# (label, prompt triggers, lib_id prefixes that satisfy it)
NAMED_FAMILIES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("ESP32", ("esp32",), ("MCU_Espressif:ESP32", "RF_Module:ESP32")),
    ("STM32", ("stm32",), ("MCU_ST_STM32",)),
    ("OLED", ("oled", "显示屏", "液晶"), ("Display_Graphic:OLED", "Display_Graphic:ER_OLED")),
    ("温度传感器", ("温度传感器", "lm75", "ds18b20", "sht3", "tmp1"),
     ("Sensor_Temperature:",)),
    ("湿度传感器", ("湿度",), ("Sensor_Humidity:",)),
    ("加速度计", ("加速度", "陀螺仪", "imu"), ("Sensor_Motion:",)),
)


def missing_named_parts(prompt: str, components: list) -> list[str]:
    """Named device families the request asked for but the design lacks."""
    folded = prompt.casefold()
    present = [str(getattr(c, "lib_id", "") or "") for c in components]
    missing: list[str] = []
    for label, triggers, prefixes in NAMED_FAMILIES:
        if not any(t in folded for t in triggers):
            continue
        if any(any(lib_id.startswith(p) for p in prefixes) for lib_id in present):
            continue
        missing.append(label)
    return missing


BLOCKS_FILE = KNOWLEDGE_DIR / "blocks.json"


def load_blocks() -> list[dict]:
    if not BLOCKS_FILE.is_file():
        return []
    try:
        data = json.loads(BLOCKS_FILE.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    return data.get("blocks", [])


def _concepts(prompt: str) -> list[str]:
    words: list[str] = []
    folded = prompt.casefold()
    for zh, terms in CONCEPTS.items():
        if zh.casefold() in folded:
            words.extend(terms)
    words.extend(w for w in re.findall(r"[A-Za-z][A-Za-z0-9_]{2,}", prompt))
    return words


def _pin_table(info: SymbolInfo, limit: int = 16) -> str:
    units = [u for u in info.units() if u > 0]
    if len(units) <= 1:
        parts = []
        for pin in info.pins_of(units[0] if units else 1):
            if pin.hidden:
                continue
            name = pin.name if pin.name not in ("", "~") else ""
            parts.append(f"{pin.number}={name}" if name else pin.number)
            if len(parts) >= limit:
                parts.append("...")
                break
        return ",".join(parts)
    # Multi-unit package: give the model one short pin list per unit.
    chunks = []
    for unit in units:
        pins = [p for p in info.pins_of(unit) if not p.hidden]
        text = ",".join(
            (f"{p.number}={p.name}" if p.name not in ("", "~") else p.number) for p in pins
        )
        chunks.append(f"u{unit}:{text}")
        if len(chunks) >= 6:
            chunks.append("...")
            break
    return "; ".join(chunks)


def _nearest_part_ids(libs: SymbolLibrary, term: str, limit: int = 3) -> list[str]:
    """Closest library matches for a part number the library does not carry.

    Requests can name a device that is absent from the installed library
    (BQ24295 is not in KiCad's Battery_Management lib).  Searching shorter and
    shorter prefixes surfaces the nearest sibling (BQ24230RGT) instead of
    leaving the catalog with no charger at all.
    """
    if len(term) < 5 or not re.search(r"\d", term):
        return []
    for cut in range(len(term) - 1, 3, -1):
        hits = libs.search([term[:cut]], limit=limit)
        if hits:
            return hits
    return []


def build_catalog(libs: SymbolLibrary, prompt: str, limit: int = 34) -> str:
    # Parts the request actually names come first: defaults alone made a
    # "ESP32 + OLED + temperature sensor" board fall back to bare connectors.
    concepts = _concepts(prompt)
    ids: list[str] = []
    # 1) exact lib_ids named by the request, 2) two closest matches per concept,
    # 3) the default palette, 4) broader search results.
    for term in concepts:
        if ":" in term and term in libs._index and term not in ids:
            ids.append(term)
    for term in concepts:
        if ":" in term:
            continue
        hits = libs.search([term], limit=2)
        if not hits:
            hits = _nearest_part_ids(libs, term)
        for lib_id in hits:
            if lib_id not in ids:
                ids.append(lib_id)
    for lib_id in DEFAULT_IDS:
        if lib_id not in ids:
            ids.append(lib_id)
    for lib_id in libs.search(concepts, limit=40):
        if lib_id not in ids:
            ids.append(lib_id)
    ids = ids[:limit]
    lines = []
    for lib_id in ids:
        try:
            info = libs.resolve(lib_id)
        except Exception:
            continue
        prefix = info.ref_prefix
        line = f"- {lib_id} [{prefix}] pins: {_pin_table(info)}"
        if info.description:
            line += f" | {info.description[:60]}"
        lines.append(line)
    return "\n".join(lines)


def blocks_text(limit: int = 6, prompt: str | None = None) -> str:
    blocks = load_blocks()
    if prompt is not None:
        query = prompt.casefold()
        blocks = [
            block
            for block in blocks
            if any(
                str(keyword).casefold() in query
                for keyword in block.get("keywords", [])
                if keyword
            )
        ]
    blocks = blocks[:limit]
    lines = []
    for block in blocks:
        comps = ", ".join(f"{c['ref']}={c['lib_id']}({c.get('value','')})" for c in block["components"])
        nets = "; ".join(f"{n['name']}=[{','.join(n['pins'])}]" for n in block["nets"])
        lines.append(f"- {block['name']}: {block.get('description','')}\n  parts: {comps}\n  internal nets: {nets}")
    return "\n".join(lines)


# Knowledge packs are loaded on demand by the caller (``kicad_pcb_agent.knowledge``)
# and injected as plain text.  The prompt only advertises which ids exist, so
# the same system prompt stays short and the detailed PCB norms live outside it.
KNOWLEDGE_PACK_IDS: dict[str, tuple[str, ...]] = {
    "design": ("principles", "pcb-layout", "pcb-power", "pcb-usb", "pcb-rf", "pcb-dfm"),
    "plan": ("principles", "pcb-layout", "pcb-dfm"),
    "repair": ("principles", "pcb-layout", "pcb-power", "pcb-usb", "pcb-dfm"),
    "modify": ("principles", "pcb-layout", "pcb-power", "pcb-usb", "pcb-dfm"),
    "review": ("principles", "pcb-review", "pcb-dfm", "pcb-usb", "pcb-rf"),
}


def knowledge_section(stage: str, knowledge: str = "") -> str:
    """Render the available-pack hint plus optional retrieved knowledge text."""
    ids = KNOWLEDGE_PACK_IDS.get(stage, ())
    section = "AVAILABLE KNOWLEDGE PACKS: " + (
        ", ".join(ids) if ids else "(none)"
    )
    if knowledge and knowledge.strip():
        section += (
            "\n\nREFERENCE KNOWLEDGE (advisory; the hard rules and the JSON "
            "contract above win on any conflict):\n" + knowledge.strip()
        )
    return "\n\n" + section


DESIGN_SYSTEM = """You are the design engine of kicad_pcb_agent, a natural-language to KiCad schematic compiler.

You DO NOT draw anything. You output ONE JSON object describing the circuit:
- "spec": board intent (title, board_type, supply, functions, constraints)
- "ir": the netlist-level circuit (components, nets, no_connect)
- "blocks_used": names of reusable blocks you applied (may be empty)

Hard rules:
1. Use ONLY lib_id values from the CATALOG below. Never invent a lib_id.
2. Pin references use "REF:PIN" where PIN must be a pin NAME from the catalog
   pin table when the symbol has names (e.g. "D1:A", "U1:XTAL1"), otherwise the
   pin NUMBER (e.g. "R1:1"). Never invent pin names.
3. Reference designators: R*, C*, D*, Q*, U*, SW*, Y*, J*, F*, L*, LS*, BT*.
   Refdes must be unique. Start at 1 for each prefix.
4. Every signal net has at least 2 pins. Power nets use class "power" and a
   standard name (GND, +5V, +3V3, VCC, VDD, VBUS, +12V, ...). Power nets may
   have one pin at the IR level; the emitter adds power symbols.
5. Give every component a value (e.g. "330", "100nF", "Red", "ATmega328P-AU").
   Use standard E-series values. Set footprint to "" unless you are sure.
6. No floating pins except intentionally unused ones listed in no_connect.
7. A LED must have a series resistor between it and the supply.
8. Decoupling: every IC with VCC/VDD gets a 100nF capacitor from that rail to GND.
9. Keep it minimal and electrically correct. Prefer the smallest part count.
10. Multi-unit packages (74HC86, 74HC00, 74HC08, 74HC32, 74HC04, ...) hold
   several gates in one chip. Place each used gate as its own component entry
   with the SAME ref and a different "unit" (1-based, units are listed in the
   catalog pin table as "u1:...; u2:..."), e.g. two XOR gates of U1:
   {"ref":"U1","unit":1,...}, {"ref":"U1","unit":2,...}. Reference the gate
   pins by their physical pin NUMBER (e.g. "U1:1", "U1:3"), which is unique
   across units. Do not create unit entries you do not use.
11. Logic chips need power: if the catalog lists a power unit (e.g. u5:7=GND,14=VCC),
   add one more component entry for that unit too and wire its VCC/GND pins to
   the supply and ground nets.
12. External interfaces need a connector: every input a user must drive and every
   output a user must read (e.g. an adder's A/B/CIN and SUM/COUT) must leave the
   board through a connector such as Connector_Generic:Conn_01x04, with one net
   per pin. Never leave a signal net that only reaches gate input pins - such a
   net has no driver and is electrically floating.
13. Implement each function exactly once. Do not add extra indicator/test
   branches that the request did not ask for (for example a second LED with its
   own resistor when the user asked for one blinking LED). If the plan already
   implements a function, do not implement it again with spare parts.
14. Do not invent performance numbers or claim controls are independent unless
    the request asks and the topology supports it; state assumptions honestly
    (a bipolar NE555 output is not rail-to-rail without a buffer).
15. Use the exact device the request names (ESP32-S3, STM32, OLED, LM75/DS18B20/
    SHT31/BME280) with the matching catalog lib_id; never replace a named module
    with a bare connector or leave the board's brain as a placeholder.
16. Every component must carry a short functional block name in "block"
    (Chinese, e.g. 充电管理 / 稳压输出 / USB 输入 / 对外接口). Components that
    cooperate belong to the same block; schematic frames and placement use it.
17. Output JSON only, no markdown, no comments.

IR JSON shape:
{"spec": {"title": str, "board_type": str, "supply": str,
          "functions": [str], "constraints": [str]},
 "ir": {"components": [{"ref": str, "lib_id": str, "value": str,
                        "footprint": str, "block": str, "notes": str}],
        "nets": [{"name": str, "pins": [str], "class": "power"|"signal"}],
        "no_connect": [str]},
 "blocks_used": [str]}
"""

DESIGN_EXAMPLE = """Input: "5V 点亮一个红色 LED，加限流电阻"
Output:
{"spec":{"title":"LED 指示灯","board_type":"led_indicator","supply":"5V",
 "functions":["点亮红色 LED"],"constraints":["5V 供电"]},
 "ir":{"components":[
   {"ref":"R1","lib_id":"Device:R","value":"330","footprint":"","block":"power_led","notes":"限流"},
   {"ref":"D1","lib_id":"Device:LED","value":"Red","footprint":"","block":"power_led","notes":""}],
  "nets":[
   {"name":"+5V","pins":["R1:1"],"class":"power"},
   {"name":"LED_A","pins":["R1:2","D1:A"],"class":"signal"},
   {"name":"GND","pins":["D1:K"],"class":"power"}],
  "no_connect":[]},
 "blocks_used":["power_led"]}
"""


def design_messages(
    user_prompt: str,
    catalog: str,
    blocks: str,
    plan_brief: str = "",
    knowledge: str = "",
) -> list[dict]:
    system = (
        DESIGN_SYSTEM
        + "\n\nCATALOG (authoritative lib_id and pin names):\n"
        + catalog
        + "\n\nOPTIONAL BLOCKS (reuse and renumber; do not copy refs blindly):\n"
        + (blocks or "(none)")
        + (("\n\n" + plan_brief) if plan_brief else "")
        + knowledge_section("design", knowledge)
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": DESIGN_EXAMPLE},
        {"role": "assistant", "content": "OK"},
        {"role": "user", "content": user_prompt},
    ]


REVIEWER1_SYSTEM = """You are an independent schematic reviewer. You did not design this circuit and must not trust it.

You receive: the design IR, the user's request, and authoritative pin tables for every
lib_id used. Check, in order:
1. STRUCTURE: unique refdes, refs referenced by nets exist, every net has >=2 pins
   (power nets may have 1), no pin in two nets, every component connected.
2. PIN TRUTH: every "REF:PIN" pin exists in the authoritative pin table with that
   exact name/number. Flag invented pins loudly.
3. ELECTRICAL SENSE: supply/ground reachable, LED has series resistor, ICs have
   decoupling caps, power class used consistently, no short between two power rails.
4. INTENT: the circuit actually implements the user's request (function, quantity,
   values), no missing part that the request demands.

Return JSON only:
{"verdict": "pass" | "fail",
 "issues": [{"code": "R1xx", "severity": "error"|"warning",
             "target": "ref or net", "message": "...", "fix": "..."}],
 "summary": "one sentence"}
Set verdict=fail if any error exists or the circuit does not implement the request.
"""


def fact_sheet(libs: SymbolLibrary, design_dict: dict) -> str:
    lines = []
    seen: set[str] = set()
    for comp in design_dict.get("ir", {}).get("components", []):
        lib_id = comp.get("lib_id", "")
        if lib_id in seen:
            continue
        seen.add(lib_id)
        try:
            info = libs.resolve(lib_id)
        except Exception as exc:
            lines.append(f"- {lib_id}: NOT FOUND ({exc})")
            continue
        named = ", ".join(
            f"{p.number}={p.name}" for p in info.pins if p.unit in (0, 1) and p.name not in ("", "~")
        )
        lines.append(f"- {lib_id}: pins {named or _pin_table(info)}")
    return "\n".join(lines)


def review1_messages(
    user_prompt: str, design_dict: dict, facts: str, knowledge: str = ""
) -> list[dict]:
    payload = json.dumps(design_dict, ensure_ascii=False, indent=1)
    return [
        {
            "role": "system",
            "content": REVIEWER1_SYSTEM
            + "\n\nAUTHORITATIVE PIN TABLES:\n"
            + facts
            + knowledge_section("review", knowledge),
        },
        {
            "role": "user",
            "content": f"USER REQUEST:\n{user_prompt}\n\nDESIGN TO REVIEW:\n{payload}",
        },
    ]


REVIEWER2_SYSTEM = """You are a schematic visual inspector. You see a rendered KiCad schematic PNG
and a compact description of the same netlist. Your job is purely visual quality control:
- symbols/labels/wires overlapping so text is unreadable
- text running off the sheet or outside the frame
- symbols or labels floating with no wire
- wires crossing through symbol bodies or text
- polarity/marking that looks obviously wrong (LED arrow direction, polarized cap)
- overall: would a human reviewer accept this drawing as clean?

How this generator draws connections (do not treat these as defects):
- Every visible pin gets a short stub; a wire that ends exactly at the far end of
  a stub IS connected. A stub end with no wire is a pin left intentionally open.
- Power pins use a short lead plus an upright +5V/GND symbol or a net label.
- Symbols are absolute; KiCad has no hidden pins. Do not infer a short from two
  parallel wires that do not share an endpoint, and do not infer LED polarity
  from wire routing - read the triangle/bar of the symbol itself.

Connectivity is NOT your job: before this image was rendered the netlist was
exported from the generated schematic and compared net-by-net with the
intended design (round-trip check). If a wire merely passes near a power
symbol, a label or another pin, that is not a connection - KiCad connects only
at shared endpoints or junction dots. Never report "pin X is on the wrong net"
as an error; the verified netlist already proves connectivity.

Severity policy (important):
- "error" ONLY for something that would make an engineer wire the board wrongly:
  a wire that clearly ends in mid-air, a pin that visually has no connection at all,
  a polarity mark that is obviously reversed, two different nets visually merged.
- Everything else - crowded text, a label sitting near a wire, a long detour,
  decoupling caps parked far away, cramped pin names - is a "warning".
  Warnings never block acceptance; do not inflate them to errors.

Evidence rule (important): every issue must cite something checkable - a net name,
a pin (R1:2), a rule id, or a coordinate/region on the sheet. An "error" without
such evidence is downgraded automatically, so do not inflate guesses.

Return JSON only:
{"verdict": "pass" | "fail",
 "issues": [{"code": "V1xx", "severity": "error"|"warning",
             "target": "area description", "message": "...", "fix": "...",
             "evidence": "net|pin|rule|coordinate that proves it"}],
 "summary": "one sentence"}
verdict is "fail" only when at least one issue has severity "error".
Be strict about real connection mistakes, but do not demand artistic beauty.
"""


def review2_text(user_prompt: str, design_dict: dict, analysis: dict | None = None) -> str:
    comps = ", ".join(
        f"{c['ref']}={c['lib_id']}({c.get('value','')})"
        for c in design_dict.get("ir", {}).get("components", [])
    )
    nets = "; ".join(
        f"{n['name']}=[{','.join(n['pins'])}]"
        for n in design_dict.get("ir", {}).get("nets", [])
    )
    return (
        f"USER REQUEST: {user_prompt}\n"
        f"COMPONENTS: {comps}\nNETS: {nets}\n\n"
        "Inspect the attached schematic render and return the JSON verdict."
    )


REPAIR_SYSTEM = """You are the repair engineer for a generated KiCad schematic.
You receive the current design JSON and the complete issue list from the
deterministic checks (schema, geometry, ERC, netlist round-trip) and/or the
independent visual reviewer. Every issue has a code, target, message and often
evidence and a concrete fix.

Return the COMPLETE corrected design JSON in the same shape (spec + ir +
blocks_used). Never return a diff and never return prose.

Rules:
- Address EVERY issue in the list. Do not stop after the first few.
- For each changed net/pin, keep the electrical intent of the user request and
  the existing refdes; do not renumber parts or rename nets without a reason.
- Fix the root cause, not the symptom: a missing pin means add the pin to the
  right net; a merged net means separate the two nets and reconnect each pin.
- Do not delete a component or a net just to make an error disappear. If a part
  genuinely must change, use an equivalent part from the catalog and state why
  in that component's notes field.
- Use only lib_ids and exact pin names from the catalog. Never invent a pin.
- Do not add unrelated circuitry. Do not touch nets that no issue mentions.
- Keep decoupling, power-class and series-resistor rules from the original
  design intact unless an issue proves they are wrong.
- The repaired design must validate again: every component has a known lib_id,
  every net pin exists, power nets are driven, and every non-power net has at
  least two pins.
- LAYOUT INTENT (optional): ir.layout guides the deterministic placer/router.
  Blocks {"name","order","side"}; constraints near/edge/keepout/fixed; nets
  {"route_first","layer":"F.Cu|B.Cu","width_mm"}. At most 12 entries, only
  existing refdes/nets, no component x/y or wire paths; keep fixed coordinates
  on the board and drop hints that conflict with an issue.
- Output the design object itself at the TOP LEVEL. Never wrap it in an
  envelope such as {"type": "json_object"}, never return a function-call
  wrapper, and never place blocks_used or any other key outside the root
  object. The first character must be "{" of the design and the last "}" must
  close the same object.
- Output JSON only, no markdown fence.
"""


def repair_messages(
    design_dict: dict, issues: list[dict], catalog: str, knowledge: str = ""
) -> list[dict]:
    header = (
        f"ISSUE COUNT: {len(issues)}. Every one must be addressed.\n"
        "Group them by root cause if several entries share one wiring mistake, "
        "but do not skip any target.\n"
    )
    return [
        {
            "role": "system",
            "content": REPAIR_SYSTEM
            + "\n\nCATALOG:\n"
            + catalog
            + knowledge_section("repair", knowledge),
        },
        {
            "role": "user",
            "content": header
            + "CURRENT DESIGN:\n"
            + json.dumps(design_dict, ensure_ascii=False, indent=1)
            + "\n\nISSUES:\n"
            + json.dumps(issues, ensure_ascii=False, indent=1),
        },
    ]


MODIFY_SYSTEM = DESIGN_SYSTEM + """

CHANGE MODE
You now receive an existing design and one change request from the user.
Return the COMPLETE updated design JSON (same shape, all components and nets),
never a diff, never prose. Preserve everything the request does not ask to
change: keep refdes, lib_id, values and net names stable. Only add/remove parts
or rewiriing that the request actually implies, then apply the hard rules again
(series resistor, decoupling, power classes, real pin names).

Output the design object itself at the TOP LEVEL, with no envelope, no
{"type": "json_object"} wrapper and no keys after the closing brace.
"""


def modify_messages(
    design_dict: dict,
    instruction: str,
    catalog: str,
    blocks: str = "",
    knowledge: str = "",
) -> list[dict]:
    system = (
        MODIFY_SYSTEM
        + "\n\nCATALOG (authoritative lib_id and pin names):\n"
        + catalog
        + ("\n\nOPTIONAL BLOCKS (reuse and renumber):\n" + blocks if blocks else "")
        + knowledge_section("modify", knowledge)
    )
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": "CURRENT DESIGN:\n"
            + json.dumps(design_dict, ensure_ascii=False, indent=1)
            + "\n\nCHANGE REQUEST:\n"
            + instruction,
        },
    ]
