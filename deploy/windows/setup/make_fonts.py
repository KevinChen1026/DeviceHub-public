"""Build the fonts embedded in the setup app (WPF cannot read woff2 or variable fonts well).

Same fonts as the dashboard: Inter for Latin text, Noto Sans TC for Chinese,
JetBrains Mono for values. Each is turned into static Regular and SemiBold
TrueType files. Noto Sans TC is cut down to the characters the setup app's
source contains (plus ASCII and common punctuation), which keeps it small;
characters outside the subset (e.g. in a device name) fall back to
Microsoft JhengHei.

Usage (called by build-agent-installer.ps1):
    uv run --with fonttools --with brotli python make_fonts.py <out_dir> <cache_dir>
"""

import sys
import urllib.request
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
STATIC_FONTS = REPO / "server" / "app" / "static" / "fonts"
NOTO_URL = "https://github.com/google/fonts/raw/main/ofl/notosanstc/NotoSansTC%5Bwght%5D.ttf"

WEIGHTS = {"Regular": 400, "SemiBold": 600}


def used_characters() -> str:
    """Every character in the setup app's source, plus printable ASCII."""
    chars = {chr(c) for c in range(0x20, 0x7F)}
    for path in list(HERE.glob("*.cs")) + list(HERE.glob("*.xaml")):
        chars.update(path.read_text(encoding="utf-8"))
    chars.update("，。、；：「」（）！？…→·—　")
    return "".join(sorted(c for c in chars if c.isprintable()))


def static_instance(
    source: Path, family: str, style: str, weight: int, out: Path, text: str | None
):
    font = TTFont(source)
    font = instancer.instantiateVariableFont(font, {"wght": weight}, updateFontNames=False)
    if text is not None:
        options = subset.Options()
        options.layout_features = ["*"]
        options.name_IDs = ["*"]
        options.notdef_outline = True
        subsetter = subset.Subsetter(options)
        subsetter.populate(text=text)
        subsetter.subset(font)
    # One family name with a style per file, so WPF sees "<family>" with two weights.
    names = font["name"]
    full = f"{family} {style}"
    for record in list(names.names):
        if record.nameID in (16, 17, 21, 22, 25):
            names.removeNames(nameID=record.nameID)
    for name_id, value in (
        (1, family),
        (2, "Regular" if style == "Regular" else style),
        (4, full),
        (6, full.replace(" ", "-")),
    ):
        names.setName(value, name_id, 3, 1, 0x409)
        names.setName(value, name_id, 1, 0, 0)
    if style != "Regular":
        # Older apps group by name ID 1/2 only; ID 16/17 carry the real family/style.
        names.setName(family, 16, 3, 1, 0x409)
        names.setName(style, 17, 3, 1, 0x409)
    font["OS/2"].usWeightClass = weight
    font.flavor = None
    font.save(out)


def main() -> None:
    out_dir, cache_dir = Path(sys.argv[1]), Path(sys.argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    noto = cache_dir / "NotoSansTC-wght.ttf"
    if not noto.exists():
        print(f"downloading {NOTO_URL}")
        urllib.request.urlretrieve(NOTO_URL, noto)

    text = used_characters()
    for style, weight in WEIGHTS.items():
        static_instance(
            STATIC_FONTS / "inter-latin-wght-normal.woff2",
            "Inter",
            style,
            weight,
            out_dir / f"Inter-{style}.ttf",
            None,
        )
        static_instance(
            noto, "Noto Sans TC", style, weight, out_dir / f"NotoSansTC-{style}.ttf", text
        )
    static_instance(
        STATIC_FONTS / "jetbrains-mono-latin-wght-normal.woff2",
        "JetBrains Mono",
        "Regular",
        400,
        out_dir / "JetBrainsMono-Regular.ttf",
        None,
    )
    for path in sorted(out_dir.glob("*.ttf")):
        print(f"{path.name}: {path.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
