"""Check the slide and master effects statically. PowerPoint execution and
rendering are covered by the manual procedure in deck-editing-rules.md.
"""

import re
from pathlib import Path

import pytest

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


def _manifest_token(body: str, variable: str, spec: str) -> str:
    """Evaluate the two assignments that feed ApplyBackgrounds' visibility decision."""
    parser = re.search(
        rf'^{variable} = "(?P<default>[^"]*)"\n'
        r'(?P<pairs>\w+) = Split\(Trim\(\w+\), "(?P<separator>[^"]+)"\)\n'
        r".*?^For (?P<index>\w+) = LBound\((?P=pairs)\) To UBound\((?P=pairs)\)\n"
        r'.*?^(?P<equals>\w+) = InStr\((?P=pairs)\((?P=index)\), "(?P<delimiter>[^"]+)"\)\n'
        r".*?^(?P<key>\w+) = LCase\(Trim\(Left\((?P=pairs)\((?P=index)\), (?P=equals) - 1\)\)\)\n"
        r'^If (?P=key) = "(?P<token_name>[^"]+)" Then\n'
        rf"^{variable} = (?P<assignment>[^\n]+)$",
        body,
        re.M | re.S,
    )
    assert parser is not None, "Unsupported ApplyBackgrounds token parsing"
    token = parser["default"]
    for pair in spec.strip().split(parser["separator"]):
        delimiter = pair.index(parser["delimiter"])
        if pair[:delimiter].strip().lower() != parser["token_name"]:
            continue
        literal = re.fullmatch(r'"([^"]*)"', parser["assignment"])
        if literal:
            token = literal[1]
        else:
            offset = re.fullmatch(
                rf"LCase\(Trim\(Mid\({parser['pairs']}\({parser['index']}\), "
                rf"{parser['equals']} \+ (\d+)\)\)\)",
                parser["assignment"],
            )
            assert offset is not None, (
                f"Unsupported token expression: {parser['assignment']}"
            )
            token = pair[delimiter + int(offset[1]) :].strip().lower()
    return token


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        pytest.param("2=/art.jpg", "msoFalse", id="omitted"),
        pytest.param("layout_graphics=show;2=/art.jpg", "msoTrue", id="show"),
        pytest.param("layout_graphics=hide;2=/art.jpg", "msoFalse", id="hide"),
    ],
)
def test_apply_backgrounds_honours_layout_graphics_on_every_slide(spec, expected):
    body = _procedure("ApplyBackgrounds")
    decision = re.search(
        r'(\w+) = \((\w+) = "([^"]*)"\)\n'
        r"For (\w+) = (\d+) To base\.Slides\.Count\n"
        r"SetLayoutGraphics base\.Slides\(\4\), \1\nNext \4",
        body,
    )
    assert decision is not None
    assert int(decision[5]) == 1
    token = _manifest_token(body, decision[2], spec)

    helper = _procedure("SetLayoutGraphics")
    show, hide = helper.split("If showThem Then\n")[1].split("\nElse\n")
    branch = show if token == decision[3] else hide
    settings = dict(re.findall(r"^sld\.([\w.]+) = (\w+)$", branch, re.M))
    for prop in (
        "DisplayMasterShapes",
        "HeadersFooters.SlideNumber.Visible",
        "HeadersFooters.Footer.Visible",
        "HeadersFooters.DateAndTime.Visible",
    ):
        assert settings[prop] == expected, prop
