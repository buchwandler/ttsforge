"""Create a tiny original two-chapter EPUB for CLI and integration examples."""

from __future__ import annotations

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

_CONTAINER = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""
_PACKAGE = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="book-id">urn:ttsforge:small-original</dc:identifier>
    <dc:title>The Lantern in the Rain</dc:title>
    <dc:creator>Mira Vale</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml"
          properties="nav"/>
    <item id="chapter-1" href="chapter-1.xhtml"
          media-type="application/xhtml+xml"/>
    <item id="chapter-2" href="chapter-2.xhtml"
          media-type="application/xhtml+xml"/>
  </manifest>
  <spine><itemref idref="chapter-1"/><itemref idref="chapter-2"/></spine>
</package>
"""
_NAVIGATION = """<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
  <head><title>Contents</title></head>
  <body><nav epub:type="toc"><ol>
    <li><a href="chapter-1.xhtml">The First Window</a></li>
    <li><a href="chapter-2.xhtml">A Light Kept Burning</a></li>
  </ol></nav></body>
</html>
"""
_CHAPTERS = (
    (
        "The First Window",
        (
            "At dusk, Neri found a brass lantern beneath the station bench. "
            "Rain tapped the glass roof while the last train waited "
            "beyond the platform."
        ),
    ),
    (
        "A Light Kept Burning",
        (
            "She carried the lantern to the keeper's cottage. "
            "By morning, a warm square of light marked the path for every traveler "
            "crossing the hill."
        ),
    ),
)


def _chapter(title: str, paragraph: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" lang="en">
  <head><title>{title}</title></head>
  <body><section><h1>{title}</h1><p>{paragraph}</p></section></body>
</html>
"""


def create_epub(destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, "w") as epub:
        epub.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        epub.writestr("META-INF/container.xml", _CONTAINER, compress_type=ZIP_DEFLATED)
        epub.writestr("OEBPS/content.opf", _PACKAGE, compress_type=ZIP_DEFLATED)
        epub.writestr("OEBPS/nav.xhtml", _NAVIGATION, compress_type=ZIP_DEFLATED)
        for number, (title, paragraph) in enumerate(_CHAPTERS, start=1):
            epub.writestr(
                f"OEBPS/chapter-{number}.xhtml",
                _chapter(title, paragraph),
                compress_type=ZIP_DEFLATED,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="destination EPUB path")
    destination = parser.parse_args().output
    create_epub(destination)
    print(f"Created original two-chapter EPUB: {destination}")


if __name__ == "__main__":
    main()
