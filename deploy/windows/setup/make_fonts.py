"""Build the fonts embedded in the setup app (WPF cannot read woff2 or variable fonts well).

Same fonts as the dashboard: Inter for Latin text, Noto Sans TC for Chinese,
JetBrains Mono for values. Each is turned into static Regular and SemiBold
TrueType files. Noto Sans TC is cut down to the characters the setup app's
source contains (plus ASCII and common punctuation), which keeps it small;
characters outside the subset (e.g. in a device name) fall back to
Microsoft JhengHei.

Inter and JetBrains Mono come from the repository (server/app/static/fonts).
Noto Sans TC is the only download: the variable TrueType from google/fonts,
pinned to one commit and checked against its SHA-256 before use, the cached
copy included. The SIL OFL 1.1 texts that must travel with the fonts are the
*-LICENSE.txt files in server/app/static/fonts; the setup app embeds them and
the engine installs them (DeviceHubSetup.csproj, installer/engine.iss).

Usage (called by build-agent-installer.ps1):
    uv run --with fonttools --with brotli python make_fonts.py <out_dir> <cache_dir>
"""

import hashlib
import re
import sys
import urllib.request
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
STATIC_FONTS = REPO / "server" / "app" / "static" / "fonts"

# --- Noto Sans TC download pin ------------------------------------------------
# The file at this google/fonts commit is the one every installer so far was
# built with (matched by git blob hash against the copy downloaded 2026-11-14).
# To update the font: take the full SHA of a newer commit that touched
# ofl/notosanstc/, download NOTO_URL with it, check it, and put its SHA-256
# (`certutil -hashfile <file> SHA256` or `sha256sum`) below.
# Changing either value later is a font update: rebuild and look at the setup app.
NOTO_COMMIT = "b950a7257470b900078f2bf3223823a8602de7e1"  # 2022-12-09, last change to the file
NOTO_SHA256 = "864727d210d54f2537bbe23b3a839436c3992af72de9322af5270897246bd44f"
NOTO_PATH = "ofl/notosanstc/NotoSansTC%5Bwght%5D.ttf"
NOTO_URL = "https://raw.githubusercontent.com/google/fonts/{commit}/" + NOTO_PATH

WEIGHTS = {"Regular": 400, "SemiBold": 600}


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_pin() -> None:
    """Stop the build with instructions while the download pin is missing or malformed."""
    problems = []
    if not re.fullmatch(r"[0-9a-f]{40}", NOTO_COMMIT):
        problems.append("NOTO_COMMIT must be a full 40-character google/fonts commit SHA")
    if not re.fullmatch(r"[0-9a-f]{64}", NOTO_SHA256):
        problems.append("NOTO_SHA256 must be the file's SHA-256 (64 lowercase hex digits)")
    if problems:
        sys.exit(
            "make_fonts.py: the Noto Sans TC download is not pinned.\n  - "
            + "\n  - ".join(problems)
            + f"\nSee the comment above NOTO_COMMIT in {Path(__file__).name} for how to set them."
        )


def noto_source(cache_dir: Path) -> Path:
    """The pinned Noto Sans TC variable font, downloaded once and checked every time."""
    check_pin()
    noto = cache_dir / f"NotoSansTC-wght-{NOTO_COMMIT[:12]}.ttf"
    if not noto.exists():
        url = NOTO_URL.format(commit=NOTO_COMMIT)
        print(f"downloading {url}")
        partial = noto.with_suffix(".part")
        urllib.request.urlretrieve(url, partial)
        actual = sha256_of(partial)
        if actual != NOTO_SHA256:
            partial.unlink()
            sys.exit(
                f"make_fonts.py: {url}\n  has SHA-256 {actual}\n  expected    {NOTO_SHA256}\n"
                "Not used. Check NOTO_COMMIT and NOTO_SHA256."
            )
        partial.replace(noto)
    actual = sha256_of(noto)
    if actual != NOTO_SHA256:
        sys.exit(
            f"make_fonts.py: cached {noto} has SHA-256 {actual}, expected {NOTO_SHA256}.\n"
            "Delete it and run the build again."
        )
    return noto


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

    noto = noto_source(cache_dir)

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
