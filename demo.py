"""Small, fictional library for the optional demo. No external files or packages."""

from datetime import date, timedelta
from io import BytesIO


NOTICE = "Illustrative only - not for construction."
PROPERTIES = (
    # Street, city, owner, PDF, CAD drawing, field file or second PDF.
    ("1842 Willow Creek Ln", "Briar Glen", "Pinewick Homes", "Site plan", "Grading plan", "Field data"),
    ("317 Meadow Ridge Dr", "Westhaven", "Meadow Ridge LLC", "House location", "Boundary survey", "Site plan"),
    ("620 Harbor Point Rd", "Cedar Vale", "Harbor Point Shops", "Grading plan", "Site plan", "Field data"),
    ("42 Linden Ct", "Briar Glen", "Linden Square LLC", "Boundary survey", "House location", "Site plan"),
    ("908 Oak Bend Ave", "Westhaven", "Oak Bend Estates", "Utility plan", "Site plan", "Field data"),
    ("110 Foundry Way", "Cedar Vale", "Foundry Commons", "Site plan", "Utility plan", "Boundary survey"),
    ("256 Pine Hollow Rd", "Briar Glen", "Pinewick Homes", "House location", "Site plan", "Field data"),
    ("72 Brookside Pl", "Westhaven", "Brookside Village", "Grading plan", "Boundary survey", "Utility plan"),
)
SHEETS = {
    "Site plan": ("C-101", "Site layout plan"),
    "House location": ("S-102", "House location survey"),
    "Boundary survey": ("S-101", "Boundary survey plat"),
    "Grading plan": ("C-201", "Lot grading plan"),
    "Utility plan": ("C-301", "Water service plan"),
    "Field data": ("P-001", "Survey control points"),
}


def _geometry(i, category):
    """Shared sheet coordinates for the fictional drawings and point tables."""
    d = i * 5
    lines = {
        "Boundary": [(88, 125), (462, 125), (488 - d, 395 + d), (109 + d, 451), (88, 125)],
        "Drive": [(192, 98), (205, 125), (205, 221), (242, 221), (242, 125), (255, 98)],
        "Building": [(201, 221), (257, 221), (257, 206), (370 + d, 206), (370 + d, 308),
                     (328 + d, 308), (328 + d, 333), (201, 333), (201, 221)],
    }
    if category == "Utility plan":
        lines["Water"] = [(25, 61), (550, 61)]
        lines["Service"] = [(314, 61), (314, 206)]
    return lines


def _pdf(commands):
    """Encode one page of vector commands using standard PDF fonts."""
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 792 540] /Contents 4 0 R "
        b"/Resources << /Font << /R 5 0 R /B 6 0 R >> >> >>",
        f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for n, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{n} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    size = len(objects) + 1
    data.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        data.extend(f"{offset:010} 00000 n \n".encode())
    data.extend(f"trailer\n<< /Size {size} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(data)


def _plan(lines, address, city, parcel, project, category, issued):
    sheet, title = SHEETS[category]
    navy, teal, gray = ".08 .20 .31", ".02 .43 .40", ".30 .40 .49"
    commands = ["1 J 1 j .87 .91 .93 RG .4 w"]
    draw = commands.append

    def label(x, y, text, size=10, color=navy, font="B"):
        draw(f"{color} rg BT /{font} {size} Tf {x} {y} Td ({text}) Tj ET")

    for x in range(44, 550, 20):
        draw(f"{x} 25 m {x} 515 l S")
    for y in range(44, 516, 20):
        draw(f"25 {y} m 550 {y} l S")
    draw(".91 .93 .95 rg 25 50 525 48 re f")
    draw(f"{gray} RG .8 w 25 50 m 550 50 l 25 98 m 550 98 l S")
    label(70, 71, address.split(" ", 1)[1].upper(), 11, gray)
    label(492, 493, "N", 12)
    draw(f"{navy} rg 496 485 m 486 452 l 496 461 l 506 452 l f")
    draw(f"{teal} RG [6 4] 0 d 123 158 m 429 158 l 437 362 l 154 408 l h S [] 0 d")
    label(140, 135, "SETBACK", 8, teal)
    if category == "Grading plan":
        draw(".72 .55 .31 RG 1 w")
        for n in range(7):
            draw(f"48 {161+n*42} m 185 {93+n*42} 358 {250+n*38} 519 {186+n*42} c S")
            label(30, 158 + n * 42, str(102 + n), 8, gray)
    for name, points in lines.items():
        x, y = points[0]
        style = {
            "Boundary": f"{teal} RG 2 w",
            "Drive": f"{gray} RG .9 w .94 .94 .92 rg",
            "Building": f"{navy} RG 1.6 w .83 .89 .93 rg",
        }.get(name, ".05 .48 .80 RG 2 w")
        draw(f"{style} {x} {y} m")
        for x, y in points[1:]:
            draw(f"{x} {y} l")
        draw("B" if name in ("Building", "Drive") else "S")
    for n, (x, y) in enumerate(lines["Boundary"][:-1], 1):
        draw(f"1 g {teal} RG 1.5 w {x-3} {y-3} 6 6 re B")
        tx = x - 21 if n in (1, 4) else x + 9
        draw(f"1 g {tx-2} {y-5} 16 11 re f")
        label(tx, y - 3, f"P{n}", 9, teal)
    label(250, 266, "BUILDING", 12)
    label(210, 191, "DRIVE", 8, gray)
    if "Service" in lines:
        label(324, 172, "WATER SERVICE", 9, ".05 .38 .70")
    draw(f"{navy} RG 1 w 24 24 744 492 re S 550 24 m 550 516 l S")
    draw(f"{navy} rg 550 430 218 86 re f")
    label(568, 485, "CIVIL   /   DEMO LIBRARY", 10, ".53 .88 .81")
    label(568, 452, title, 16, "1 1 1")
    label(568, 399, "PROPERTY", 9, teal)
    label(568, 374, address, 14)
    label(568, 355, f"{city}, VA", 12, gray, "R")
    for n, (key, value) in enumerate((("PARCEL", parcel), ("PROJECT", project), ("DATE", issued))):
        y = 303 - n * 40
        draw(f".78 .84 .87 RG .6 w 568 {y+25} m 750 {y+25} l S")
        label(568, y, key, 9, teal)
        label(638, y, value, 11)
    label(568, 159, "SHEET", 9, teal)
    label(568, 119, sheet, 33)
    label(568, 68, "FICTIONAL PROPERTY   /   NO SCALE", 9, gray)
    label(568, 47, NOTICE, 9, navy)
    return _pdf(commands)


def _dxf(lines, address, project, category):
    # R12 ASCII entities. Keep all coordinates in the same arbitrary local grid.
    rows = ["0", "SECTION", "2", "HEADER", "9", "$ACADVER", "1", "AC1009",
            "0", "ENDSEC", "0", "SECTION", "2", "ENTITIES"]
    if category == "Grading plan":
        for n in range(7):
            lines[f"Contour-{102+n}"] = [(48, 161+n*42), (150, 141+n*41),
                                         (370, 205+n*39), (519, 186+n*42)]
    for layer, points in lines.items():
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            rows.extend(("0", "LINE", "8", layer, "10", x1, "20", y1, "30", 0,
                         "11", x2, "21", y2, "31", 0))
    for y, text in ((72, f"{address} / {project} / {category}"), (50, NOTICE)):
        rows.extend(("0", "TEXT", "8", "Labels", "10", 88, "20", y, "30", 0, "40", 10, "1", text))
    rows.extend(("0", "ENDSEC", "0", "EOF", ""))
    return "\r\n".join(map(str, rows)).encode("ascii")


def seed(db):
    """Populate a fresh demo library with fictional properties and real file formats."""
    # Stagger the drawings across projects, then upload in date order.
    days_ago = [(52, 16, 0), (45, 1, 3), (62, 24, 5), (38, 12, 8),
                (6, 21, 29), (132, 7, 19), (92, 37, 2), (151, 14, 76)]
    documents = []
    for i, (address, city, owner, primary, cad, extra) in enumerate(PROPERTIES):
        project = f"26-{182 - i * 7:04}"
        parcel = f"08-{41+i:02}-{12+i*3:03}"
        prop = db.create_property({
            "address": address, "city": city, "owner": owner, "state": "VA",
            "zip": ("23041", "23072", "23126")[i % 3], "parcel_id": parcel,
            "county": ("Summit", "Eastbrook", "South Branch")[i % 3], "notes": "Fictional property.",
            "subdivision": ("Pine Ridge", "Heron Cove", "Alder Woods")[i % 3],
            "lot": str(14+i), "section": str(3+i//3), "block": "B" if not i else "",
        })
        for j, category in enumerate((extra, cad, primary)):
            issued = (date(2026, 12, 17) - timedelta(days=days_ago[i][j])).isoformat()
            lines = _geometry(i, category)
            sheet, title = SHEETS[category]
            if category == "Field data":
                ext = "csv"
                rows = ["project,point,easting,northing,notes"]
                for n, (x, y) in enumerate(lines["Boundary"][:-1], 1):
                    rows.append(f"{project},P{n},{x},{y},{NOTICE}")
                payload = ("\r\n".join(rows) + "\r\n").encode("ascii")
            elif j == 1:
                ext = "dxf"
                payload = _dxf(lines, address, project, category)
            else:
                ext = "pdf"
                payload = _plan(lines, address, city, parcel, project, category, issued)
            documents.append((f"{project}_{sheet}_{title}.{ext}", payload, {
                "title": title, "category": category, "property_id": prop["id"],
                "project_number": project, "revision": "B" if j == 2 and i % 2 == 0 else "A",
                "tags": "demo, " + ("commercial" if i in (2, 5) else "residential"),
                "notes": NOTICE, "doc_date": issued,
            }))
    for filename, payload, metadata in sorted(documents, key=lambda doc: doc[2]["doc_date"]):
        db.add_document(BytesIO(payload), len(payload), filename, metadata)


def sample_sources(db, root, worker):
    """Two disposable project trees provide examples for the review queue."""
    for i, (name, description) in enumerate((("Surveys", "Survey archive"), ("Design", "Civil design"))):
        prop = db.get_property(i+1)
        path = (root / name / "Pine Ridge" / "Section 3" / "Lot 14" / prop["address"]
                if not i else root / name / ("Parcel " + prop["parcel_id"]))
        path.mkdir(parents=True)
        drawing = db.search_documents({"property_id": prop["id"], "format": "CAD"})["items"][0]
        file, _ = db.open_version(drawing["version_id"])
        with file:
            (path / drawing["filename"]).write_bytes(file.read())
        # The same issued plan on two drives plus a later revision. Preassign the
        # examples so the two original drawings are the only pending decisions.
        folder = (root / name / "Issued" if i else path.parent / "Issued")
        folder.mkdir(parents=True)
        for rev in ("AB" if i else "A"):
            sheet = folder / f"26-0182 SP Rev {rev}.dxf"
            sheet.write_bytes(_dxf(_geometry(0, "Site plan"), PROPERTIES[0][0], "26-0182", "Site plan Rev "+rev))
            db.catalog_reference(sheet, 1)
        worker.register(root / name, {"name": description, "extensions": ["dxf"],
                                      "layout": "" if i else "{subdivision}/{section}/{lot}",
                                      "aliases": "SP=Site plan"})
        worker.run_once()
    worker.start()
