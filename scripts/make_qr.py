"""Makes the QR code for the hospital insurance desk, and a printable poster.

The family scans the QR at the desk; it opens Buddy (the live Cloud Run app)
on their phone, where they attach the e-card photo and press the call button.

Writes (committed, so the README can show them):
    docs/qr_bima_buddy.png        the QR code alone (high error correction:
                                  still scans when printed small or creased)
    docs/desk_poster.html         an A5 poster in Hindi, Bengali and English
                                  with the QR; open it in a browser and print
                                  (HTML, because the browser shapes Hindi and
                                  Bengali letters correctly; Pillow here cannot)

Run from the project root:
    python scripts/make_qr.py
    python scripts/make_qr.py --url https://<your-service>.run.app/dev-ui/
"""

import argparse
import html
import sys
from pathlib import Path

import qrcode
from qrcode.constants import ERROR_CORRECT_H

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
LIVE_URL = "https://bima-buddy-w5a3pcin4a-uc.a.run.app/dev-ui/?app=bima_buddy"

POSTER = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Swasthya-Bima Buddy: hospital insurance desk poster</title>
<style>
  @page {{ size: A5; margin: 10mm; }}
  body {{ font-family: "Nirmala UI", "Noto Sans", "Noto Sans Devanagari", "Noto Sans Bengali", sans-serif;
          margin: 0; color: #1a1a1a; }}
  .poster {{ max-width: 148mm; margin: 0 auto; padding: 8mm; text-align: center;
             border: 3px solid #0b6e4f; border-radius: 6mm; }}
  h1 {{ margin: 0 0 2mm; font-size: 22pt; color: #0b6e4f; }}
  .tag {{ margin: 0 0 4mm; font-size: 11pt; }}
  img {{ width: 70mm; height: 70mm; }}
  .lines p {{ margin: 2mm 0; font-size: 13pt; }}
  ol {{ text-align: left; font-size: 10.5pt; margin: 4mm 6mm; padding-left: 6mm; }}
  .small {{ font-size: 8.5pt; color: #555; margin-top: 4mm; }}
  .url {{ font-family: monospace; font-size: 8pt; word-break: break-all; }}
</style>
</head>
<body>
<div class="poster">
  <h1>Swasthya-Bima Buddy</h1>
  <p class="tag">Health-insurance help for the patient's family, by voice</p>
  <img src="qr_bima_buddy.png" alt="QR code to open Swasthya-Bima Buddy">
  <div class="lines">
    <p>बीमा या क्लेम का सवाल? स्कैन कीजिए और हिंदी में बात कीजिए।</p>
    <p>বিমা বা ক্লেমের প্রশ্ন? স্ক্যান করুন, বাংলায় কথা বলুন।</p>
    <p>Insurance or claim question? Scan and talk in English or Hinglish.</p>
  </div>
  <ol>
    <li>Scan the QR. Choose <b>bima_buddy</b> if asked.</li>
    <li>Attach a photo of the policy e-card with the paperclip and press send.</li>
    <li>Press the call (phone) button and speak.</li>
  </ol>
  <p class="small">Buddy explains the policy with the clause, estimates what the family may pay,
  raises the claim and the cashless request after you say "haan", emails the document list,
  and asks a claims officer to call you back. The insurer decides every claim.</p>
  <p class="url">{url}</p>
</div>
</body>
</html>
"""


def make_qr(url: str, path: Path) -> None:
    qr = qrcode.QRCode(error_correction=ERROR_CORRECT_H, box_size=12, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    qr.make_image(fill_color="black", back_color="white").save(path)


def main() -> None:
    """Writes the QR code PNG and the printable desk poster into docs/."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=LIVE_URL, help=f"the address the QR opens (default {LIVE_URL})")
    args = parser.parse_args()
    if not args.url.startswith("https://"):
        sys.exit("The QR should open an https:// address (the phone's microphone needs https).")

    DOCS.mkdir(exist_ok=True)
    make_qr(args.url, DOCS / "qr_bima_buddy.png")
    (DOCS / "desk_poster.html").write_text(POSTER.format(url=html.escape(args.url)), encoding="utf-8")
    print(f"QR for {args.url}\n  docs/qr_bima_buddy.png\n  docs/desk_poster.html  (open in a browser, print A5)")


if __name__ == "__main__":
    main()
