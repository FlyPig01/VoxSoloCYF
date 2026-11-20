"""Render the native SVG master into a deterministic multi-image Windows ICO."""
from __future__ import annotations

import argparse
from pathlib import Path
import struct


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    source = args.source or root / "ui/assets/app-icon.svg"
    target = args.output or source.with_suffix(".ico")

    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, QRectF
    from PySide6.QtGui import QColor, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    renderer = QSvgRenderer(str(source))
    if not renderer.isValid():
        raise ValueError(f"Invalid SVG: {source}")
    images = []
    for size in (16, 24, 32, 48, 64, 128, 256):
        image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter)
        painter.end()
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise RuntimeError("PNG encoding failed")
        images.append((size, bytes(data)))
    offset = 6 + 16 * len(images)
    entries = []
    for size, data in images:
        entries.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(struct.pack("<HHH", 0, 1, len(images)) + b"".join(entries) + b"".join(data for _, data in images))
    if args.preview:
        preview = QImage(640, 300, QImage.Format.Format_ARGB32_Premultiplied)
        painter = QPainter(preview)
        painter.fillRect(0, 0, 640, 150, QColor("#F5F7F5"))
        painter.fillRect(0, 150, 640, 150, QColor("#17211D"))
        for row in (0, 150):
            x = 18
            for size in (16, 24, 32, 48, 64, 128):
                renderer.render(painter, QRectF(x, row + (150 - size) / 2, size, size))
                x += size + 18
        painter.end()
        preview.save(str(source.with_name("app-icon-preview.png")))
    print(target)


if __name__ == "__main__":
    main()
