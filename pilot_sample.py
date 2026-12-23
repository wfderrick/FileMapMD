"""Deterministic, empty files for FileMapMD's local metadata indexing pilot."""

import os
from pathlib import Path


_PROJECTS = ("Alder Grove", "Quartz Bend", "Juniper Run", "Finch Hill", "Willow Spur")
# Working drawings, issued sheets, field data. Vary the folder depth by project.
_LAYOUTS = (
    ("Civil 3D/Design", "Submittals/60 Percent", "Survey/Raw"),
    ("CAD", "Plans", "Survey"),
    ("Production/C3D/Model", "Issued/Permit", "Data/Field"),
)


def _project_files(number):
    job = f"SIM-{number:04d}"
    name = _PROJECTS[(number - 1) % len(_PROJECTS)]
    project = Path(f"{job} {name}")
    cad, issued, field = _LAYOUTS[(number - 1) % len(_LAYOUTS)]
    # Generic names deliberately repeat in different projects.
    for folder, filename in (
        (cad, f"{job} C-101 Site Plan.dwg"),
        (issued, f"{job} C-101 Site Plan.pdf"),
        (field, "Survey Points.csv"),
        (cad, "Existing Ground.dwg"),
        (issued, f"{job} Boundary Survey.pdf"),
        (cad, f"{job} C-201 Grading.dwg"),
        (issued, f"{job} C-201 Grading Rev B.pdf"),
        (field, f"{job} Surface LandXML.xml"),
        (cad, f"{job} Road Alignment.dwg"),
        (issued, f"{job} Road Profile.pdf"),
        (cad, f"{job} C-301 Utilities.dwg"),
        (issued, f"{job} C-301 Utilities.pdf"),
        (field, f"{job} Traverse.fbk"),
        (cad, f"{job} Storm Pipe Network.dwg"),
        (issued, f"{job} Drainage Report.pdf"),
        (cad, f"{job} C-401 Erosion Control.dwg"),
        (issued, f"{job} C-401 Erosion Control.pdf"),
        (field, f"{job} Parcels.shp"),
        (cad, f"{job} House Location.dwg"),
        (issued, f"{job} House Location.pdf"),
        (cad, f"{job} C-501 Details.dwg"),
        (issued, f"{job} C-501 Details.pdf"),
        (cad, f"{job} Earthwork Volumes.xlsx"),
        (cad, f"{job} As Built.dwg"),
        (issued, f"{job} As Built.pdf"),
    ):
        yield project / folder / filename


def create_sample(root, count=1000, *, progress=None, cancelled=None):
    """Create a fresh child of a caller-owned local temporary directory.

    Return its path. The caller owns cleanup, including after cancellation.
    The placeholders have reproducible names and modification times, with
    no drawing or document payloads.
    """
    if type(count) is not int or not 1 <= count <= 10_000:
        raise ValueError("Choose a whole number of files from 1 to 10,000.")
    root = Path(root)
    if str(root).startswith(("\\\\", "//")) or ".." in root.parts:
        raise ValueError("Use a new folder inside a local temporary directory.")
    if cancelled is not None and cancelled():
        raise InterruptedError("Sample creation cancelled.")
    root.mkdir()
    folders = set()
    paths = (path for number in range(1, count + 1) for path in _project_files(number))
    for index in range(count):
        if cancelled is not None and cancelled():
            raise InterruptedError("Sample creation cancelled.")
        path = root / next(paths)
        if path.parent not in folders:
            path.parent.mkdir(parents=True)
            folders.add(path.parent)
        path.touch(exist_ok=False)
        stamp = 1_704_067_200 + index * 3600  # Hourly from 2024-01-01 UTC.
        os.utime(path, (stamp, stamp))
        created = index + 1
        if progress is not None and (created % 100 == 0 or created == count):
            progress(created)
    return root
