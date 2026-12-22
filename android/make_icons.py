"""Erzeugt die App-Symbole in allen Android-Dichten aus dem Web-Icon."""
import os
import sys

from PIL import Image

SIZES = {
    "mipmap-mdpi": 48,
    "mipmap-hdpi": 72,
    "mipmap-xhdpi": 96,
    "mipmap-xxhdpi": 144,
    "mipmap-xxxhdpi": 192,
}


def main() -> int:
    if len(sys.argv) != 3:
        print("Nutzung: make_icons.py <quelle.png> <res-ordner>", file=sys.stderr)
        return 2
    source, res_dir = sys.argv[1], sys.argv[2]
    if not os.path.isfile(source):
        print(f"Quelle fehlt: {source}", file=sys.stderr)
        return 1
    image = Image.open(source).convert("RGBA")
    for folder, size in SIZES.items():
        target_dir = os.path.join(res_dir, folder)
        os.makedirs(target_dir, exist_ok=True)
        icon = image.resize((size, size), Image.LANCZOS)
        icon.save(os.path.join(target_dir, "ic_launcher.png"), "PNG")
    print("Symbole erzeugt:", ", ".join(f"{k}={v}" for k, v in SIZES.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
