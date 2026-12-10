from kicad_pcb_agent.design_brief import build_brief


def test_brief_extracts_rails_buses_and_layers() -> None:
    prompt = "设计一片 ESP32-S3 传感器扩展板，3.3V 供电，USB-C 输入，I2C 温度传感器，双层板，必须留调试接口。"
    brief = build_brief(prompt)
    assert "+3.3V" in brief.rails or "3.3V" in brief.rails
    assert "I2C" in brief.buses
    assert "USB" in brief.buses
    assert brief.layers == "2-layer"
    assert any("调试" in item for item in brief.constraints)


def test_brief_is_empty_for_vague_prompt() -> None:
    brief = build_brief("做一个板子")
    assert brief.to_dict() == {
        "rails": [],
        "buses": [],
        "support": [],
        "layers": "",
        "constraints": [],
    }
    assert brief.text() == ""


def test_brief_text_mentions_each_contract_section() -> None:
    brief = build_brief("5V 转 3.3V，I2C 传感器，必须有去耦和上拉，四层板。")
    text = brief.text()
    assert "Required rails" in text
    assert "Required buses" in text
    assert "Required support" in text
    assert "4-layer" in text
