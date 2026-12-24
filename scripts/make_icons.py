"""生成 PWA 图标（app/static/icons/）：和页眉的 logo 一样，青绿渐变底 + 白色心跳线。

改了 logo 之后重新运行：.venv\\Scripts\\python.exe -m scripts.make_icons
"""
from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "app" / "static" / "icons"
# 与 base.html 里的 icons.brand 相同（24×24 视框）：M3 12h4l2.5-6 4 12 2.5-6H21
PULSE = [(3, 12), (7, 12), (9.5, 6), (13.5, 18), (16, 12), (21, 12)]
TOP, BOTTOM = (0x2D, 0xD4, 0xBF), (0x0F, 0x76, 0x6E)  # .brand-logo 的渐变（135°）
SS = 4  # 先画 4 倍大再缩小，边缘平滑


def _gradient(n: int) -> Image.Image:
    img = Image.new("RGB", (n, n))
    px = img.load()
    for y in range(n):
        for x in range(n):
            t = (x + y) / (2 * (n - 1))
            px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(TOP, BOTTOM))
    return img


def icon(size: int, *, rounded: bool, content: float) -> Image.Image:
    """content = 心跳线视框占边长的比例（maskable 图标要留安全区）。"""
    n = size * SS
    img = _gradient(n).convert("RGBA")
    if rounded:  # 普通图标：圆角方块，四角透明（和页眉 logo 一样 9/30 的圆角）
        mask = Image.new("L", (n, n), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, n - 1, n - 1), radius=round(n * 0.3), fill=255)
        img.putalpha(mask)
    box = n * content
    off = (n - box) / 2
    pts = [(off + x / 24 * box, off + y / 24 * box) for x, y in PULSE]
    w = round(2.2 / 24 * box)
    d = ImageDraw.Draw(img)
    d.line(pts, fill="white", width=w, joint="curve")
    for p in (pts[0], pts[-1]):  # 圆头
        d.ellipse((p[0] - w / 2, p[1] - w / 2, p[0] + w / 2, p[1] + w / 2), fill="white")
    return img.resize((size, size), Image.LANCZOS)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for s in (192, 512):
        icon(s, rounded=True, content=0.8).save(OUT / f"icon-{s}.png")
        icon(s, rounded=False, content=0.6).save(OUT / f"maskable-{s}.png")
    icon(180, rounded=False, content=0.7).convert("RGB").save(OUT / "apple-touch-icon.png")  # iOS 自己切圆角
    icon(32, rounded=True, content=0.9).save(OUT / "favicon-32.png")
    print(f"图标已生成：{OUT}")


if __name__ == "__main__":
    main()
