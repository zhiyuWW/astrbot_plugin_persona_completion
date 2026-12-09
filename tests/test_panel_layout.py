"""面板布局回归：左侧分栏必须固定，不随右侧内容滚动（sticky 定位）。"""
from pathlib import Path

CSS = Path(__file__).resolve().parents[1] / "pages" / "persona_completion" / "style.css"


def test_side_column_is_sticky() -> None:
    css = CSS.read_text(encoding="utf-8")
    side = next(line for line in css.splitlines() if line.startswith(".side {"))
    assert "position: sticky" in side
    assert "top: 0" in side
    assert "align-self: flex-start" in side
    assert "height: 100vh" in side
