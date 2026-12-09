"""Заменяет надпись на табличке контейнера: стирает старый текст (inpaint) и рисует новый хромом."""
import sys
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

src, dst, text = sys.argv[1], sys.argv[2], sys.argv[3]
img = cv2.imread(src)
x0, y0, x1, y1 = 206, 344, 1108, 450                     # область старой надписи внутри таблички
CX, CY = 657, 397                                        # центр таблички
roi = img[y0:y1, x0:x1]
hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
mask = ((hsv[..., 2] > 95) | ((hsv[..., 1] > 90) & (hsv[..., 0] < 35) & (hsv[..., 2] > 60))).astype(np.uint8) * 255
mask = cv2.dilate(mask, np.ones((7, 7), np.uint8), iterations=2)
full = np.zeros(img.shape[:2], np.uint8); full[y0:y1, x0:x1] = mask
# хвост старого «_» у левого края таблички
lx0, ly0, lx1, ly1 = 186, 418, 212, 449
tail = cv2.cvtColor(img[ly0:ly1, lx0:lx1], cv2.COLOR_BGR2HSV)
full[ly0:ly1, lx0:lx1] |= cv2.dilate(((tail[..., 2] > 110).astype(np.uint8) * 255), np.ones((5, 5), np.uint8))
img = cv2.inpaint(img, full, 9, cv2.INPAINT_TELEA)
# сглаживаем только стёртые места (мягкая маска), остальная фактура таблички остаётся
soft = cv2.GaussianBlur(full.astype(np.float32) / 255, (0, 0), 4)[..., None]
blur = cv2.GaussianBlur(img, (0, 0), 5).astype(np.float32) * 0.8
img = np.clip(img * (1 - soft) + blur * soft, 0, 255).astype(np.uint8)
pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB)).convert("RGBA")
font = ImageFont.truetype("/usr/share/fonts/truetype/google-fonts/ofl/montserrat/Montserrat-Italic[wght].ttf", 100)
font.set_variation_by_axes([900])
W, H = x1 - x0, y1 - y0
size = 130
while True:
    font = ImageFont.truetype("/usr/share/fonts/truetype/google-fonts/ofl/montserrat/Montserrat-Italic[wght].ttf", size)
    font.set_variation_by_axes([900])
    bb = font.getbbox(text, stroke_width=5)
    if bb[2] - bb[0] <= 840 and bb[3] - bb[1] <= 112:
        break
    size -= 2
tw, th = bb[2] - bb[0], bb[3] - bb[1]
tx, ty = CX - tw // 2 - bb[0], CY - th // 2 - bb[1]

layer = Image.new("RGBA", pil.size, (0, 0, 0, 0))
# свечение и тень
glow = Image.new("L", pil.size, 0); ImageDraw.Draw(glow).text((tx, ty), text, font=font, fill=255, stroke_width=8)
glow = glow.filter(ImageFilter.GaussianBlur(10))
pil = Image.alpha_composite(pil, Image.merge("RGBA", [Image.new("L", pil.size, 255), Image.new("L", pil.size, 215),
                                                      Image.new("L", pil.size, 120), glow.point(lambda v: v * 0.55)]))
shadow = Image.new("L", pil.size, 0); ImageDraw.Draw(shadow).text((tx + 4, ty + 6), text, font=font, fill=255, stroke_width=6)
pil = Image.alpha_composite(pil, Image.merge("RGBA", [Image.new("L", pil.size, 0)] * 3 + [shadow.filter(ImageFilter.GaussianBlur(3)).point(lambda v: v * 0.8)]))
# обводка: тёмная + золотая
outline = Image.new("L", pil.size, 0); ImageDraw.Draw(outline).text((tx, ty), text, font=font, fill=255, stroke_width=6)
gold_o = Image.new("RGBA", pil.size, (120, 80, 20, 255)); gold_o.putalpha(outline)
pil = Image.alpha_composite(pil, gold_o)
outline2 = Image.new("L", pil.size, 0); ImageDraw.Draw(outline2).text((tx, ty), text, font=font, fill=255, stroke_width=3)
dark = Image.new("RGBA", pil.size, (20, 18, 12, 255)); dark.putalpha(outline2)
pil = Image.alpha_composite(pil, dark)
# хромовая заливка: вертикальный градиент с бликом
grad = np.zeros((pil.size[1], pil.size[0], 3), np.uint8)
top, bot = ty + bb[1], ty + bb[3]
for y in range(max(0, top - 2), min(pil.size[1], bot + 2)):
    t = (y - top) / max(1, bot - top)
    if t < 0.45:   c = np.array([255, 255, 255]) * (1 - t / 0.45) + np.array([205, 210, 218]) * (t / 0.45)
    elif t < 0.55: c = np.array([120, 125, 135])
    else:          c = np.array([150, 155, 165]) * (1 - (t - .55) / .45) + np.array([250, 236, 190]) * ((t - .55) / .45)
    grad[y] = c
fillmask = Image.new("L", pil.size, 0); ImageDraw.Draw(fillmask).text((tx, ty), text, font=font, fill=255)
chrome = Image.fromarray(grad).convert("RGBA"); chrome.putalpha(fillmask)
pil = Image.alpha_composite(pil, chrome)
pil.convert("RGB").save(dst, quality=95)
print("font size", size)
