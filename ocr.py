"""Image orientation correction + OCR transcription using the OpenAI vision API."""

import base64
import io
import json
import re

from openai import OpenAI
from PIL import Image, ImageOps

try:  # Optional HEIC/HEIF support (iPhone photos)
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:  # pragma: no cover
    pass

# Max long side sent for transcription (keeps text legible but tokens reasonable)
TRANSCRIBE_MAX_SIDE = 2048
# Smaller preview is enough to judge orientation
ORIENT_MAX_SIDE = 1024

ORIENT_PROMPT = (
    "You are checking the orientation of a photo of printed text. "
    "Determine how many degrees the image must be rotated CLOCKWISE so the text "
    "reads normally (upright, left-to-right lines running horizontally). "
    'Answer ONLY with JSON: {"rotation": 0} where rotation is one of 0, 90, 180, 270.'
)

TRANSCRIBE_PROMPT = (
    "Transcribe ALL the printed text in this image exactly as written, preserving "
    "the original language, spelling, punctuation, paragraph breaks and reading order "
    "(handle multiple columns in natural reading order). Do not translate, summarize, "
    "correct or add commentary. Do not wrap the output in code fences. "
    "If a word is illegible write [illegible]. If there is no text, output nothing."
)


def make_client(api_key: str) -> OpenAI:
    return OpenAI(api_key=api_key, max_retries=6, timeout=180)


def load_image(path: str) -> Image.Image:
    """Open an image and apply its EXIF orientation tag (camera rotation)."""
    img = Image.open(path)
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    return img


def _to_data_url(img: Image.Image, max_side: int) -> str:
    im = img.copy()
    im.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=90)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def _vision_call(client: OpenAI, model: str, prompt: str, data_url: str, json_mode=False) -> str:
    kwargs = {}
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url, "detail": "high"}},
                ],
            }
        ],
        **kwargs,
    )
    return (resp.choices[0].message.content or "").strip()


def detect_rotation(client: OpenAI, model: str, img: Image.Image) -> int:
    """Return clockwise rotation (0/90/180/270) needed to make the text upright."""
    raw = _vision_call(client, model, ORIENT_PROMPT, _to_data_url(img, ORIENT_MAX_SIDE), json_mode=True)
    try:
        value = int(json.loads(raw).get("rotation", 0))
    except (ValueError, TypeError, AttributeError):
        m = re.search(r"\b(0|90|180|270)\b", raw)
        value = int(m.group(1)) if m else 0
    return value if value in (0, 90, 180, 270) else 0


def rotate_clockwise(img: Image.Image, degrees: int) -> Image.Image:
    if degrees == 0:
        return img
    # PIL rotates counter-clockwise for positive angles
    return img.rotate(-degrees, expand=True)


def transcribe(client: OpenAI, model: str, img: Image.Image) -> str:
    text = _vision_call(client, model, TRANSCRIBE_PROMPT, _to_data_url(img, TRANSCRIBE_MAX_SIDE))
    # Strip accidental code fences
    text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    return text


def process_image(client: OpenAI, model: str, path: str) -> tuple[str, int]:
    """Fix orientation, then OCR. Returns (text, rotation_applied)."""
    img = load_image(path)
    rotation = detect_rotation(client, model, img)
    img = rotate_clockwise(img, rotation)
    return transcribe(client, model, img), rotation
