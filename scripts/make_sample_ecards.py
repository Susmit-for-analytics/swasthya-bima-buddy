"""Makes synthetic e-card photos for testing the e-card reader.

Every card is invented: fake people, fake policy numbers, a "SAMPLE - NOT A
REAL CARD" banner, plain layout with no logos. Only the insurer and plan names
are real, so the Policy Expert can find the matching wording. Never test with
real people's cards.

Each card is saved in eight versions: the conditions the shortlist feedback
asks about, and the other ways phone photos go wrong in a ward:
    sharp        clean photo
    blur         out of focus but still readable (Gaussian blur radius 2)
    heavy_blur   unreadable (radius 4); the reader must ask for a retake
    tilt         card rotated on a table
    dark         low light
    glare        a light reflection washes out part of the text
    shake        motion blur from a shaking hand
    small        card far from the camera, saved as a low-quality JPEG

Run from the project root:
    python scripts/make_sample_ecards.py
Writes PNGs to samples/ecards/ and the true values to samples/ecards/truth.json.
"""

import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

OUT_DIR = Path(__file__).resolve().parent.parent / "samples" / "ecards"

# The true values printed on each card (the answer key for accuracy tests).
SAMPLE_CARDS = {
    "care_supreme": {
        "insurer": "Care Health Insurance Ltd",
        "plan_name": "Care Supreme",
        "policy_number": "SMP71234567",
        "member_name": "Ramesh Kumar Das",
        "member_id": "CHM-55102938",
        "sum_insured": "5,00,000",
        "valid_from": "01/04/2026",
        "valid_to": "31/03/2027",
        "tpa_name": "In-house claims team",
        "tpa_helpline": "1800-000-1111",
    },
    "icici_advantedge": {
        "insurer": "ICICI Lombard General Insurance",
        "plan_name": "Health AdvantEdge",
        "policy_number": "4128/SMP/88231044/00/000",
        "member_name": "Sunita Ghosh",
        "member_id": "IL-77013562",
        "sum_insured": "10,00,000",
        "valid_from": "15/08/2026",
        "valid_to": "14/08/2027",
        "tpa_name": "In-house (ICICI Lombard)",
        "tpa_helpline": "1800-000-2222",
    },
    "aditya_activ": {
        "insurer": "Aditya Birla Health Insurance",
        "plan_name": "Activ Health Platinum Enhanced",
        "policy_number": "SMP-21-26-0045671",
        "member_name": "Arjun Mehta",
        "member_id": "ABH-30984417",
        "sum_insured": "7,50,000",
        "valid_from": "10/01/2026",
        "valid_to": "09/01/2027",
        "tpa_name": "In-house (ABHI)",
        "tpa_helpline": "1800-000-3333",
    },
    "national_mediclaim": {
        "insurer": "National Insurance Co. Ltd",
        "plan_name": "National Mediclaim Policy",
        "policy_number": "SMP5100342876",
        "member_name": "Priya Banerjee",
        "member_id": "NIC-40028811",
        "sum_insured": "3,00,000",
        "valid_from": "01/07/2026",
        "valid_to": "30/06/2027",
        "tpa_name": "Sample Health TPA Pvt Ltd",
        "tpa_helpline": "1800-000-4444",
    },
    "sbi_retail": {
        "insurer": "SBI General Insurance",
        "plan_name": "Retail Health Insurance",
        "policy_number": "SMP0000H00918273",
        "member_name": "Mohammed Irfan Sheikh",
        "member_id": "SBIG-62250099",
        "sum_insured": "4,00,000",
        "valid_from": "20/05/2026",
        "valid_to": "19/05/2027",
        "tpa_name": "Sample Health TPA Pvt Ltd",
        "tpa_helpline": "1800-000-5555",
    },
}

LABELS = [
    ("plan_name", "Plan"),
    ("policy_number", "Policy No"),
    ("member_name", "Member Name"),
    ("member_id", "Member ID"),
    ("sum_insured", "Sum Insured (Rs.)"),
    ("valid_from", "Valid From"),
    ("valid_to", "Valid To"),
    ("tpa_name", "TPA"),
    ("tpa_helpline", "Claims Helpline"),
]


def draw_card(fields: dict) -> Image.Image:
    """Draws one e-card (1000 x 630 px, the shape of a bank card)."""
    card = Image.new("RGB", (1000, 630), "white")
    d = ImageDraw.Draw(card)
    title = ImageFont.load_default(size=40)
    text = ImageFont.load_default(size=28)
    small = ImageFont.load_default(size=22)

    d.rectangle([0, 0, 1000, 90], fill=(20, 70, 140))
    d.text((30, 22), fields["insurer"], font=title, fill="white")
    d.text((30, 100), "HEALTH INSURANCE E-CARD", font=small, fill=(20, 70, 140))

    y = 145
    for key, label in LABELS:
        d.text((30, y), f"{label}:", font=text, fill=(90, 90, 90))
        d.text((330, y), fields[key], font=text, fill="black")
        y += 46

    d.rectangle([0, 585, 1000, 630], fill=(200, 30, 30))
    d.text((300, 594), "SAMPLE - NOT A REAL CARD", font=small, fill="white")
    return card


def on_table(card: Image.Image, angle: float = 0) -> Image.Image:
    """Places the card on a grey 'table' background, as a phone photo would."""
    if angle:
        card = card.rotate(angle, expand=True, fillcolor=(150, 140, 130), resample=Image.BICUBIC)
    photo = Image.new("RGB", (card.width + 160, card.height + 160), (150, 140, 130))
    photo.paste(card, (80, 80))
    return photo


def glare(photo: Image.Image) -> Image.Image:
    """A soft white reflection over the middle of the card (lamp or window)."""
    mask = Image.new("L", photo.size, 0)
    w, h = photo.size
    ImageDraw.Draw(mask).ellipse([w * 0.38, h * 0.30, w * 0.78, h * 0.62], fill=235)
    mask = mask.filter(ImageFilter.GaussianBlur(25))
    return Image.composite(Image.new("RGB", photo.size, "white"), photo, mask)


def shake(photo: Image.Image) -> Image.Image:
    """Sideways motion blur, as from a shaking hand."""
    line = ImageFilter.Kernel((5, 5), [0] * 10 + [1] * 5 + [0] * 10, scale=5)
    for _ in range(3):
        photo = photo.filter(line)
    return photo


def small(photo: Image.Image, width: int = 320, quality: int = 35) -> Image.Image:
    """The card photographed from far away and saved as a low-quality JPEG."""
    tiny = photo.resize((width, round(photo.height * width / photo.width)), Image.LANCZOS)
    buf = io.BytesIO()
    tiny.save(buf, format="JPEG", quality=quality)
    return Image.open(io.BytesIO(buf.getvalue())).convert("RGB")


def variants(card: Image.Image) -> dict[str, Image.Image]:
    """The eight photo conditions for one card."""
    sharp = on_table(card)
    return {
        "sharp": sharp,
        "blur": sharp.filter(ImageFilter.GaussianBlur(radius=2)),
        "heavy_blur": sharp.filter(ImageFilter.GaussianBlur(radius=4)),
        "tilt": on_table(card, angle=9),
        "dark": ImageEnhance.Brightness(sharp).enhance(0.35),
        "glare": glare(sharp),
        "shake": shake(sharp),
        "small": small(sharp),
    }


def main() -> None:
    """Draws every sample card in every photo condition and writes the answer key."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, fields in SAMPLE_CARDS.items():
        for condition, img in variants(draw_card(fields)).items():
            path = OUT_DIR / f"{name}_{condition}.png"
            img.save(path)
            print("wrote", path.relative_to(OUT_DIR.parent.parent))
    (OUT_DIR / "truth.json").write_text(json.dumps(SAMPLE_CARDS, indent=2), encoding="utf-8")
    print("wrote samples/ecards/truth.json")


if __name__ == "__main__":
    main()
