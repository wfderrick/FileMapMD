"""Fictional two-page FileMapMD demo. Only the field report needs OCR."""

from contextlib import closing
import zlib


def _sheet(field_report):
    navy, teal, gray = ".08 .20 .31", ".02 .40 .37", ".29 .36 .43"
    commands = []

    def text(x, y, value, size=13, color=navy, font="R"):
        # All strings below are fixed ASCII without PDF delimiters.
        commands.append(f"{color} rg BT /{font} {size} Tf {x} {y} Td ({value}) Tj ET")

    def rule(y):
        commands.append(f".76 .82 .85 RG .7 w 48 {y} m 564 {y} l S")

    if field_report:
        title, kind, date = "Kingfisher Landing", "FIELD REPORT", "16 OCT 2026"
        summary = "Morning walk along the east shoreline at low tide."
        heading = "Observation log"
        rows = (
            ("08:15", "The crew marked the north end of the timber wall."),
            ("08:40", "A gap in the cap boards aligns with the third post."),
            ("09:05", "Reeds concealed the outlet below the east ramp."),
        )
        action = "Confirm the outlet location during the next visit."
    else:
        title, kind, date = "Seawall survey", "TRANSMITTAL", "19 OCT 2026"
        summary = "Please review the enclosed field report before revising the site plan."
        heading = "Review request"
        rows = (
            ("Enclosure", "Field report from the October 16 shoreline visit, page 2."),
            ("Scope", "Check the wall limits against the boundary survey."),
            ("Reply", "Send a marked copy to the project engineer by October 23."),
        )
        action = "Leave the outlet off the plan until the crew verifies its position."

    text(48, 738, "CIVIL   /   DEMO LIBRARY", 11, teal, "B")
    text(345, 738, kind, 11, navy, "B")
    text(492, 738, date, 11, gray)
    commands.append(f"{teal} rg 48 718 516 3 re f")
    text(48, 651, title, 34, navy, "B")
    text(48, 619, summary, 14)
    rule(586)
    for x, y, label, value in (
        (48, 556, "SITE ADDRESS", "620 Harbor Point Rd, Cedar Vale, VA"),
        (361, 556, "JOB NUMBER", "26-0168"),
        (48, 494, "PROJECT ENGINEER", "Mara Finch"),
        (361, 494, "TAX ACCOUNT", "08-43-018"),
    ):
        text(x, y, label, 11, teal, "B")
        text(x, y - 23, value, 14)
    rule(444)
    text(48, 392, heading, 20, navy, "B")
    for i, (label, note) in enumerate(rows):
        y = 350 - i * 54
        text(48, y, label, 13, teal, "B")
        text(148, y, note)
        rule(y - 21)
    commands.append(f".92 .96 .96 rg 48 112 516 77 re f {teal} rg 48 112 4 77 re f")
    text(68, 161, "FOLLOW-UP", 11, teal, "B")
    text(68, 135, action, 14)
    rule(78)
    text(48, 53, "Fictional demo record. Not for construction.", 11, gray)
    text(510, 53, "2 of 2" if field_report else "1 of 2", 11, navy, "B")
    return "\n".join(commands).encode("ascii")


def _stream(data, attributes=""):
    return f"<< {attributes} /Length {len(data)} >>\nstream\n".encode() + data + b"\nendstream"


def _document(front, scan=None):
    """Use standard PDF fonts and omit the second page for the temporary render."""
    page = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 7 0 R] /Count 2 >>" if scan else
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        page + b"/Contents 4 0 R /Resources << /Font << /R 5 0 R /B 6 0 R >> >> >>",
        _stream(front),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    if scan:
        objects.extend([
            page + b"/Contents 8 0 R /Resources << /XObject << /Scan 9 0 R >> >> >>",
            _stream(b"q 612 0 0 792 0 0 cm /Scan Do Q"),
            _stream(zlib.compress(scan.buffer), f"/Type /XObject /Subtype /Image /Width {scan.width} "
                    f"/Height {scan.height} /ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode"),
        ])
    data = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = ["0000000000 65535 f "]
    for number, obj in enumerate(objects, 1):
        offsets.append(f"{len(data):010} 00000 n ")
        data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    start = len(data)
    data.extend(f"xref\n0 {len(offsets)}\n".encode() + "\n".join(offsets).encode())
    data.extend(f"\ntrailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode())
    return bytes(data)


def build_sample_pdf() -> bytes:
    """Generate the sample in memory, only on request in the local PDF worker."""
    import pypdfium2 as pdfium

    # A 612 pt page at 3x has no Gray8 stride padding. Embed only the pixels.
    with pdfium.PdfDocument(_document(_sheet(True))) as source:
        with closing(source[0].render(scale=3, grayscale=True)) as scan:
            return _document(_sheet(False), scan)
