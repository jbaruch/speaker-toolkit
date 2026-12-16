"""Static contract for the bare-base deck behavior in RunDeckOps.bas.

VBA cannot run in CI. These assertions pin the statements PowerPoint must
execute: no transition on built and expanded slides, and layout graphics hidden
unless the backgrounds spec opts in.
"""

import re
from pathlib import Path

BAS = (
    Path(__file__).parents[1]
    / "skills"
    / "presentation-creator"
    / "scripts"
    / "RunDeckOps.bas"
)


def _function(name: str) -> str:
    module = BAS.read_text(encoding="utf-8")
    body = re.search(rf"Public Function {name}\(.*?\nEnd Function", module, re.DOTALL)
    assert body is not None, name
    return body.group(0)


def test_built_and_expanded_slides_have_no_transition():
    module = BAS.read_text(encoding="utf-8")
    assert "EntryEffect = ppEffectNone" in module
    for macro in ("BuildDeck", "ExpandBuilds"):
        body = _function(macro)
        assert "ClearMasterTransitions base" in body
        assert "ClearSlideTransition " in body


def test_created_slides_hide_layout_graphics():
    for macro in ("BuildDeck", "ExpandBuilds"):
        body = _function(macro)
        assert re.search(r"SetLayoutGraphics \w+, False", body)


def test_apply_backgrounds_honours_layout_graphics_on_every_slide():
    body = _function("ApplyBackgrounds")
    assert 'leftKey = "layout_graphics"' in body
    assert "SetLayoutGraphics base.Slides(gi), showGraphics" in body
    module = BAS.read_text(encoding="utf-8")
    helper = re.search(
        r"Private Sub SetLayoutGraphics\(.*?\nEnd Sub", module, re.DOTALL
    )
    assert helper is not None
    source = helper.group(0)
    assert "DisplayMasterShapes = msoFalse" in source
    assert "SlideNumber.Visible = msoFalse" in source
    assert "Footer.Visible = msoFalse" in source
    assert "DateAndTime.Visible = msoFalse" in source
    assert "DisplayMasterShapes = msoTrue" in source
