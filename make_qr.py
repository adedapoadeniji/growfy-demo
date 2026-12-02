"""Make a GROWFY-branded QR code for a link.

Usage: python make_qr.py https://xxxx-5000.uks1.devtunnels.ms
Needs: pip install "qrcode[pil]"
"""
import os
import sys

import qrcode
from PIL import Image, ImageDraw, ImageFont
from qrcode.image.styledpil import StyledPilImage
from qrcode.image.styles.colormasks import SolidFillColorMask
from qrcode.image.styles.moduledrawers import RoundedModuleDrawer

HERE = os.path.dirname(__file__)
LOGO = os.path.join(HERE, "static", "growfy_logo.jpeg")
OUT = os.path.join(HERE, "static", "growfy_qr.png")
GREEN = (14, 116, 66)
WHITE = (255, 255, 255)


def rounded(img, radius):
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, *img.size), radius, fill=255)
    out = Image.new("RGBA", img.size)
    out.paste(img, mask=mask)
    return out


def make_qr(url):
    # High error correction lets the code still scan with the logo covering the middle
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=20, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    code = qr.make_image(image_factory=StyledPilImage, module_drawer=RoundedModuleDrawer(),
                         color_mask=SolidFillColorMask(back_color=WHITE, front_color=GREEN)).convert("RGBA")

    # Logo covers about 22% of the width, on a white rounded pad
    size = code.size[0]
    logo_size = size * 22 // 100
    pad = logo_size // 10
    logo = rounded(Image.open(LOGO).convert("RGB").resize((logo_size, logo_size), Image.LANCZOS), logo_size // 6)
    backing = Image.new("RGBA", (logo_size + 2 * pad,) * 2)
    ImageDraw.Draw(backing).rounded_rectangle((0, 0, *backing.size), (logo_size + 2 * pad) // 5, fill=WHITE)
    backing.paste(logo, (pad, pad), logo)
    code.paste(backing, ((size - backing.size[0]) // 2,) * 2, backing)

    # Caption under the code
    caption_h = size // 7
    card = Image.new("RGB", (size, size + caption_h), WHITE)
    card.paste(code, (0, 0), code)
    draw = ImageDraw.Draw(card)
    font = ImageFont.load_default(size=size // 18)
    text = "Scan to try GROWFY"
    w = draw.textlength(text, font=font)
    draw.text(((size - w) / 2, size - size // 40), text, fill=GREEN, font=font)
    card.save(OUT)
    return OUT


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].startswith("http"):
        sys.exit("Usage: python make_qr.py https://your-forwarded-address")
    print("Saved", make_qr(sys.argv[1]))
