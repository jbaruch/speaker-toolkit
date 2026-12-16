"""Check the slide and master effects statically. PowerPoint execution and
rendering are covered by the manual procedure in deck-editing-rules.md.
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


def _procedure(name: str) -> str:
    module = BAS.read_text(encoding="utf-8")
    body = re.search(
        rf"(?:Function|Sub) {name}\(.*?\nEnd (?:Function|Sub)", module, re.S
    )
    assert body is not None, name
    return "\n".join(
        line.strip()
        for line in body.group().splitlines()
        if line.strip() and not line.lstrip().startswith("'")
    )


def test_built_and_expanded_slides_have_no_transition():
    # A slide override alone leaves the template fade on the master.
    masters = _procedure("ClearMasterTransitions")
    assert re.search(
        r"For Each (\w+) In pres\.Designs\n"
        r"\1\.SlideMaster\.SlideShowTransition\.EntryEffect = ppEffectNone\nNext \1",
        masters,
    )
    assert re.search(
        r"^sld\.SlideShowTransition\.EntryEffect = ppEffectNone$",
        _procedure("ClearSlideTransition"),
        re.M,
    )
    for macro in ("BuildDeck", "ExpandBuilds"):
        body = _procedure(macro)
        assert "ClearMasterTransitions base" in body
        assert re.search(
            r"Set (\w+) = base\.Slides\.AddSlide\(.*\)\nClearSlideTransition \1$",
            body,
            re.M,
        ), macro


def test_created_slides_hide_layout_graphics():
    for macro in ("BuildDeck", "ExpandBuilds"):
        body = _procedure(macro)
        created = re.search(r"Set (\w+) = base\.Slides\.AddSlide\(", body)
        assert created is not None
        assert f"SetLayoutGraphics {created[1]}, False" in body[created.end() :], macro


def test_apply_backgrounds_honours_layout_graphics_on_every_slide():
    body = _procedure("ApplyBackgrounds")
    assert 'leftKey = "layout_graphics"' in body
    # Follow the parsed token through the decision and the inclusive slide range.
    decision = re.search(
        r'(\w+) = \(graphicsTok = "(\w+)"\)\n'
        r"For (\w+) = (\d+) To base\.Slides\.Count\n"
        r"SetLayoutGraphics base\.Slides\(\3\), \1\nNext \3",
        body,
    )
    assert decision is not None
    assert int(decision[4]) == 1
    helper = _procedure("SetLayoutGraphics")
    show, hide = helper.split("If showThem Then\n")[1].split("\nElse\n")
    for token, expected in [
        ("", "msoFalse"),
        ("hide", "msoFalse"),
        ("show", "msoTrue"),
    ]:
        branch = show if token == decision[2] else hide
        settings = dict(re.findall(r"^sld\.([\w.]+) = (\w+)$", branch, re.M))
        for prop in (
            "DisplayMasterShapes",
            "HeadersFooters.SlideNumber.Visible",
            "HeadersFooters.Footer.Visible",
            "HeadersFooters.DateAndTime.Visible",
        ):
            assert settings[prop] == expected, (token, prop)
