"""四段式协议标签流式过滤器测试。"""

from __future__ import annotations

from app.api.v1.chat import _SectionTagFilter


def _collect(chunks: list[str]) -> str:
    flt = _SectionTagFilter()
    parts = [flt.feed(chunk) for chunk in chunks]
    parts.append(flt.flush())
    return "".join(parts)


def test_filter_removes_tags_and_separates_sections() -> None:
    text = (
        "<共情>听到你最近很累。</共情>\n"
        "<洞察>先把情绪和事件分开。</洞察>\n"
        "<依据>[1] PERMA 模型。</依据>\n"
        "<微行动>写下三件可控的事。</微行动>"
    )
    cleaned = _collect([text])
    assert cleaned == "听到你最近很累。\n\n先把情绪和事件分开。\n\n[1] PERMA 模型。"
    assert "<" not in cleaned and "微行动" not in cleaned


def test_filter_handles_split_tags_across_chunks() -> None:
    chunks = ["<共", "情>你好", "呀</共", "情>\n<洞", "察>洞察内容</洞察>"]
    cleaned = _collect(chunks)
    assert cleaned == "你好呀\n\n洞察内容"


def test_filter_drops_micro_action_when_split() -> None:
    chunks = ["<共情>共情</共情><微", "行动>秘密", "行动</微行动>", "<洞察>后续</洞察>"]
    cleaned = _collect(chunks)
    assert cleaned == "共情\n\n后续"
    assert "秘密" not in cleaned
