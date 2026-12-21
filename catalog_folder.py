"""Catalog existing project files in place. Preview by default, never move files."""

import argparse
from itertools import islice
from collections import Counter
import os
from pathlib import Path
import sqlite3
import stat
import sys

from library import AppError, open_library as Library, default_data_dir


EXTENSIONS = frozenset("""
    dwg dws dwt dxf dwf dwfx dgn dgnlib rvt rfa ifc nwd nwc nwf skp plt
    ctb stb shx pat lin pcp pc3 dst sat stp step iges igs obj stl 3dm
    shp dbf prj cpg sbn sbx qix kml kmz gpx geojson gpkg mxd aprx lyr lyrx
    las laz e57 rcp rcs xyz pts dem sid ecw tfw jgw pgw jp2
    crd fbk job rw5 sdr raw dat xml landxml csv tsv txt json
    pdf tif tiff jpg jpeg png bmp gif webp heic svg
    doc docx docm rtf odt xls xlsx xlsm ods ppt pptx msg eml zip rar 7z
""".split())
IGNORED_NAMES = {
    "$recycle.bin", "system volume information", "node_modules", "__pycache__",
    "desktop.ini", "thumbs.db",
}


def is_link(info: os.stat_result) -> bool:
    # Windows junctions can look like directories even when following links is off.
    return stat.S_ISLNK(info.st_mode) or (
        os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    )


def record_error(path, error, counts):
    counts["errors"] += 1
    print(f"Error reading {path} - {error}", file=sys.stderr)


def candidates(root: Path, data_dir: Path, all_files: bool, counts: Counter):
    """Walk iteratively, keeping only one directory handle open on deep shares."""
    pending = [root]
    while pending:
        folder = pending.pop()
        try:
            if is_link(folder.lstat()) or folder == data_dir:
                counts["skipped"] += 1
                continue
            with os.scandir(folder) as entries:
                for entry in entries:
                    name = entry.name.casefold()
                    if name.startswith((".", "~$")) or name in IGNORED_NAMES:
                        counts["skipped"] += 1
                        continue
                    path = Path(entry.path)
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError as exc:
                        record_error(path, exc, counts)
                        continue
                    if is_link(info):
                        counts["skipped"] += 1
                    elif stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    elif not stat.S_ISREG(info.st_mode) or name.endswith(
                        (".tmp", ".dwl", ".dwl2", ".sv$", ".part", ".crdownload")
                    ):
                        counts["skipped"] += 1
                    elif not all_files and path.suffix[1:].casefold() not in EXTENSIONS:
                        counts["other"] += 1
                    else:
                        yield path
        except OSError as exc:
            record_error(folder, exc, counts)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Preview a folder tree or link its files to the local library in place. "
                    "The originals must remain accessible at their current paths.",
        epilog="Repeat with --apply to refresh changed files. Rescans preserve edited "
               "metadata and never remove missing files from the catalog.",
    )
    parser.add_argument("folder", type=Path, help="project folder to scan, including subfolders")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir(),
                        help="use the same data folder as the app (default %(default)s)")
    parser.add_argument("--property-id", type=int, metavar="ID",
                        help="assign newly linked files to this property (default unassigned)")
    parser.add_argument("--all-files", action="store_true",
                        help="include uncommon extensions as well as engineering and office files")
    parser.add_argument("--verbose", action="store_true", help="list every eligible file")
    parser.add_argument("--apply", action="store_true", help="save links in the database")
    args = parser.parse_args(argv)
    if args.property_id is not None and args.property_id < 1:
        parser.error("--property-id must be positive")

    try:
        folder = args.folder.expanduser()
        if is_link(folder.lstat()) or not folder.is_dir():
            parser.error("select a directory that is not a symlink or junction")
        root = folder.resolve(strict=True)
        data_dir = args.data_dir.expanduser().resolve()
        if root == data_dir or data_dir in root.parents:
            parser.error("the source folder must be outside the app data folder")
        db = None
        if args.apply:
            db = Library(data_dir)
            if args.property_id is not None:
                db.get_property(args.property_id)

        counts = Counter()
        print(f"{'Cataloging' if args.apply else 'Previewing'} {root}")
        files = candidates(root, data_dir, args.all_files, counts)
        if db is None:
            for path in files:
                counts["eligible"] += 1
                if args.verbose or counts["eligible"] <= 10:
                    print(path.relative_to(root))
                elif counts["eligible"] == 11:
                    print("... use --verbose to list all eligible files")
        else:
            while batch := list(islice(files, 100)):
                with db.catalog_batch() as link:
                    for path in batch:
                        counts["eligible"] += 1
                        try:
                            status = link(path, args.property_id)
                        except (AppError, OSError) as exc:
                            record_error(path, exc, counts)
                            continue
                        counts[status] += 1
                        if args.verbose:
                            print(f"{status}  {path.relative_to(root)}")
                if not args.verbose and counts["eligible"] % 500 == 0:
                    print(f"Processed {counts['eligible']:,} files", flush=True)
    except (AppError, OSError, sqlite3.Error) as exc:
        print(f"Catalog stopped - {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped. Rerun the same command to resume.", file=sys.stderr)
        return 130

    print(f"{counts['eligible']:,} eligible files, {counts['skipped']:,} skipped files or "
          f"folders, {counts['errors']:,} errors")
    if counts["other"]:
        print(f"Excluded {counts['other']:,} other files. Use --all-files to include them.")
    if args.apply:
        print(f"{counts['created']:,} created, {counts['updated']:,} updated, "
              f"{counts['unchanged']:,} unchanged")
    else:
        print("Preview only. Add --apply to save links. Property IDs are checked on import.")
    return 1 if counts["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
