"""Interactive Windows launcher for the same preview-first folder importer."""
from pathlib import Path

from catalog_folder import main as catalog
from library import AppError, open_library, default_data_dir


def pick_folder():
    try:
        import tkinter as tk
        from tkinter.filedialog import askdirectory

        root = tk.Tk()
        root.withdraw()
        try:
            return askdirectory(parent=root, title="FileMapMD - Choose a project folder", mustexist=True)
        finally:
            root.destroy()
    except ImportError:
        return input("Project folder path (blank cancels) > ").strip().strip('"')


def main():
    print("FileMapMD   |  Link a project folder to the local library\n"
          "Select a folder to preview its files. Originals will stay where they are.\n")
    folder = pick_folder()
    if not folder:
        return 0
    args = [str(Path(folder).resolve())]
    code = catalog(args)
    if code:
        print("Resolve the preview errors before trying again.")
        return code
    print("\nChoose a property for newly linked files. Look up its library ID under Properties.")
    prop_id = input("Library ID (leave blank to skip) > ").strip()
    if prop_id:
        if not prop_id.isascii() or not prop_id.isdigit() or not 0 < int(prop_id) < 10**18:
            print("Enter a valid library ID.")
            return 1
        data_dir = default_data_dir()
        try:
            prop = open_library(data_dir).get_property(int(prop_id))
        except AppError as exc:
            print(exc)
            return 1
        print("New files will be assigned to", prop["address"] or prop["parcel_id"], prop["city"])
        args.extend(["--property-id", prop_id])
    print(f"Local library folder  {default_data_dir()}")
    if input("Type YES to link this folder and its subfolders > ").strip().upper() != "YES":
        print("Canceled.")
        return 0
    code = catalog(args + ["--apply"])
    print("Refresh the Documents page in FileMapMD to see the results.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
