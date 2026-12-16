import io

from PIL import Image, ImageDraw

from mls import crests as CR


def png(fill, ring=None, size=200):
    """A round crest on a transparent square, optionally with a coloured rim."""
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((10, 10, size - 10, size - 10), fill=fill + (255,))
    if ring:
        d.ellipse((10, 10, size - 10, size - 10), outline=ring + (255,), width=6)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def test_navy_crest_is_dim_and_white_is_not():
    navy = CR.measure(png((0x13, 0x22, 0x57)))
    white = CR.measure(png((0xFF, 0xFF, 0xFF)))
    assert navy["lum"] < 0.05 and navy["shown"] < 0.05
    assert white["lum"] > 0.9 and white["shown"] > 0.95


def test_transparent_corners_do_not_count():
    # the same white disc, measured alone: the empty corners around it change nothing
    assert CR.measure(png((0xFF, 0xFF, 0xFF), size=400))["shown"] > 0.95


def test_a_thin_bright_rim_does_not_rescue_a_black_roundel():
    m = CR.measure(png((0x10, 0x10, 0x10), ring=(0xF7, 0xB5, 0xCD)))
    team = {"logo": "plain.png", "logo_dark": "dark.png"}
    assert CR.dim(team, {"dark.png": m})
    assert not CR.dim(team, {"dark.png": CR.measure(png((0xF0, 0xC2, 0x5A)))})


def test_unmeasured_or_crestless_clubs_are_left_alone():
    assert not CR.dim({"logo": "a.png"}, {})
    assert not CR.dim({"logo_dark": "d.png"}, {"d.png": {"lum": 0.0, "shown": 0.0}})
