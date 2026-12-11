"""Exercise the actual RDNA 4 service with an image and its published local endpoint."""
import io
import json
from urllib.request import Request, urlopen

from PIL import Image, ImageDraw, ImageFont


def main():
    address = "http://127.0.0.1:8091"
    with urlopen(address + "/health", timeout=5) as response:
        device = json.load(response)
    if device.get("backend") != "rocm" or device.get("architecture") not in {"gfx1200", "gfx1201"}:
        raise RuntimeError("O OCR não confirmou uma GPU RDNA 4.")

    image = Image.new("RGB", (1400, 250), "white")
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 48)
    ImageDraw.Draw(image).text((55, 80), "O protocolo registrou 25 amostras.", fill="black", font=font)
    payload = io.BytesIO()
    image.save(payload, format="PNG")
    request = Request(address + "/recognize", data=payload.getvalue(), headers={"Content-Type": "image/png"})
    with urlopen(request, timeout=90) as response:
        result = json.load(response)
    if not {"protocolo", "25", "amostras"}.issubset(result["text"].casefold().replace(".", "").split()):
        raise RuntimeError("A GPU não reconheceu o texto e o número do teste.")
    print(f"OCR confirmado na GPU AMD {device['architecture']}: {result['text']}")


if __name__ == "__main__":
    main()
