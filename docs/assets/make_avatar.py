"""Draws the sigbot brand assets: sigbot-avatar.png (the bot's Signal profile picture) and
banner.png, the wide README header. Both share one face-bubble drawing.
Run: uv run --no-project --with pillow python docs/assets/make_avatar.py"""
from PIL import Image, ImageDraw
import os
OUT = os.path.dirname(os.path.abspath(__file__)) + "/"  # writes next to this script
S = 2048  # avatar canvas; draw big, downscale for smooth edges
CORAL1, CORAL2 = (255, 138, 112), (255, 94, 120)

def gradient(w, h, c1, c2):
    img = Image.new("RGB", (w, h), c1); d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(c1, c2)))
    return img

def finish(img, name, size=(512, 512)):
    img.resize(size, Image.LANCZOS).save(OUT + name)

def face_bubble():
    """The white chat bubble with the smiling face, on a transparent S x S layer —
    the single source of truth shared by the avatar and the banner."""
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0)); d = ImageDraw.Draw(layer)
    d.rounded_rectangle([380, 470, 1668, 1450], radius=360, fill="white")
    d.polygon([(620, 1380), (560, 1700), (900, 1430)], fill="white")              # bubble tail
    for x in (800, 1248):
        d.ellipse([x - 70, 820, x + 70, 1000], fill=(60, 40, 70))                # eyes
        d.ellipse([x - 25, 850, x + 15, 895], fill="white")                      # eye shine
    d.arc([820, 930, 1228, 1230], start=20, end=160, fill=(60, 40, 70), width=58)  # smile
    for x in (690, 1358):
        d.ellipse([x - 70, 1060, x + 70, 1130], fill=(255, 160, 170))            # blush
    return layer

def spark(d, cx, cy, r, fill):
    """4-point spark, like a tiny star of a new message."""
    w = r / 3.2
    d.polygon([(cx, cy - r), (cx + w, cy - w), (cx + r, cy), (cx + w, cy + w),
               (cx, cy + r), (cx - w, cy + w), (cx - r, cy), (cx - w, cy - w)], fill=fill)

# avatar: the face bubble on a warm coral gradient
img = gradient(S, S, CORAL1, CORAL2).convert("RGBA")
img.alpha_composite(face_bubble())
finish(img.convert("RGB"), "sigbot-avatar.png")

# banner — the wide README header: same coral, the face bubble center stage,
# translucent echo bubbles and sparks around it. Drawn 2x, downscaled to 1920x480.
BW, BH = 3840, 960
img = gradient(BW, BH, CORAL1, CORAL2).convert("RGBA")

deco = Image.new("RGBA", (BW, BH), (0, 0, 0, 0)); d = ImageDraw.Draw(deco)
# echo bubbles, outlined, tail down-left like the main one
for (x, y, w_, h_, width, alpha) in [(640, 200, 320, 240, 24, 120), (2880, 560, 260, 190, 20, 95)]:
    d.rounded_rectangle([x, y, x + w_, y + h_], radius=min(h_ // 2, 80),
                        outline=(255, 255, 255, alpha), width=width)
    d.polygon([(x + w_ * 0.2, y + h_ * 0.92), (x + w_ * 0.1, y + h_ * 1.3), (x + w_ * 0.5, y + h_ * 0.95)],
              fill=(255, 255, 255, alpha))
# one small filled bubble bottom-left, ghosted
d.rounded_rectangle([1190, 640, 1430, 800], radius=70, fill=(255, 255, 255, 60))
d.polygon([(1245, 790), (1225, 880), (1340, 792)], fill=(255, 255, 255, 60))
# sparks in warm yellow
for (sx, sy, sr, alpha) in [(1050, 250, 70, 230), (2740, 210, 45, 200), (3050, 800, 55, 170), (850, 770, 35, 150)]:
    spark(d, sx, sy, sr, (255, 220, 110, alpha))
img.alpha_composite(deco)

scale = 1500  # face-bubble layer size on the banner canvas
layer = face_bubble().resize((scale, scale), Image.LANCZOS)
img.alpha_composite(layer, (BW // 2 - scale // 2, BH // 2 - scale // 2 + 30))
finish(img.convert("RGB"), "banner.png", size=(1920, 480))
print("ok")
