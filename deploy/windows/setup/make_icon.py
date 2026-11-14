"""Draw DeviceHub.ico: the "DH" mark from the dashboard (light rounded square,
dark bold letters), at every size Windows asks for.

    uv run --no-project --with pillow --with fonttools --with brotli python make_icon.py

Writes DeviceHub.ico next to this file; it is committed, so builds do not need this.
"""

import io
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
INTER = HERE.parents[2] / "server" / "app" / "static" / "fonts" / "inter-latin-wght-normal.woff2"
SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
BG = (231, 233, 236, 255)  # --text (#E7E9EC), as the sidebar mark
FG = (15, 17, 19, 255)  # --bg (#0F1113)


def bold_inter() -> io.BytesIO:
    font = instancer.instantiateVariableFont(TTFont(INTER), {"wght": 700})
    font.flavor = None
    data = io.BytesIO()
    font.save(data)
    data.seek(0)
    return data


def draw(size: int, font_data: bytes) -> Image.Image:
    # Draw large and scale down, so small sizes stay smooth.
    scale = 8
    big = size * scale
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    canvas = ImageDraw.Draw(image)
    radius = round(big * 0.25)
    canvas.rounded_rectangle((0, 0, big - 1, big - 1), radius=radius, fill=BG)
    font = ImageFont.truetype(io.BytesIO(font_data), round(big * 0.46))
    box = canvas.textbbox((0, 0), "DH", font=font)
    x = (big - (box[2] - box[0])) / 2 - box[0]
    y = (big - (box[3] - box[1])) / 2 - box[1]
    canvas.text((x, y), "DH", font=font, fill=FG)
    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    font_data = bold_inter().getvalue()
    images = [draw(size, font_data) for size in SIZES]
    out = HERE / "DeviceHub.ico"
    images[-1].save(out, format="ICO", sizes=[(s, s) for s in SIZES], append_images=images[:-1])
    images[-1].save(HERE.parents[2] / "build" / "DeviceHub-icon-256.png")
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
