# Civil 3D drawing tools

## Try a drawing

Restart FileMapMD, choose **Documents → Civil 3D drawings**, then **Try sample DWG**. The local library links to the separate [sample library](http://127.0.0.1:8765/demo/#cad). In the sample, select **Try sample DWG** to generate and inspect a fictional drawing. Close its details and search for **Heron C402** to find it by its title block. Open **26-0182 SP Rev A.dxf** and inspect it to try the linework preview and see the related B revision.

The sample library cannot launch Autodesk software. All its data disappears when FileMapMD stops.

## Inspect project files

1. Use a trusted operator workstation. Back up the catalog and stop older workers before upgrading to SQLite schema 5 or updating the PostgreSQL tables.
2. Link a small approved folder containing a DWG or DXF. For a project with external references, retain the original folder tree and use UNC paths the workstation can access.
3. Open the drawing and select **Inspect drawing**. FileMapMD reads the current file with a separate local [ACadSharp](https://www.nuget.org/packages/ACadSharp/3.8.67) process. Default folder scans remain metadata-only. The reader requires the Windows .NET 8 Desktop Runtime. It processes one trusted drawing at a time, up to 128 MiB and 75 seconds per inspection.
4. Review the preview, summary properties, block attributes, drawing text, layer names and external references. These fields become searchable. They can contain confidential names, notes and project paths. Limit access to the operator console, catalog, search view and backups. The staff site retains its existing Windows permission checks and has no launch action.
5. Use **Inspect again** to refresh the report. **Forget** removes the saved report, preview and drawing text from live search. Neither action edits the original file. A stored revision or a changed or missing file detected by a registered rescan invalidates the previous report. Changes that preserve size and modification time may go undetected. Backups may retain earlier results.

The reader uses an embedded DWG thumbnail where supported. Otherwise it draws an approximate 2D view from model-space lines, polylines, circles and arcs. It may omit block geometry, bulges, layouts, 3D transformations, Civil objects and other features. The report limits include 8,000 line segments, 200 layer names, 150 attributes, 300 text strings, 128 references and 120,000 searchable characters. Some drawings may be unsupported or only partly readable. Use the original in Civil 3D for engineering decisions.

### Reference and revision checks

FileMapMD compares reference paths with catalog entries without following paths found inside a drawing. Relative paths use the linked drawing's original folder. Stored copies may lack that context. Search paths, drive mappings and alternate UNC names can affect resolution.

| Indicator | Meaning |
| --- | --- |
| In catalog | An indexed path matches. Open the related record to review it. |
| Missing on scan | A registered source previously contained the path and a completed scan marked it missing. |
| Source unavailable | The catalog source is disabled, offline or reporting an error. |
| Unverified | FileMapMD cannot establish a matching path. Confirm in Civil 3D. |
| Later label | A related filename has a higher numeric or single-letter revision label. Verify the approved issue and date with the project team. |

## Launch the original

On Windows, FileMapMD checks standard Autodesk installation folders for an AutoCAD executable with the Civil 3D module. To select a specific installation, set `FILEMAPMD_ACAD_EXE` to the full path of that installation's `acad.exe` before starting the operator console. The [Autodesk startup switch guide](https://help.autodesk.com/view/ACD/2025/ENU/?caas=caas%2Fsfdcarticles%2Fsfdcarticles%2FStartup-switches-for-AutoCAD.html) describes product selection.

Select **Open in Civil 3D** on an available linked drawing, review the original path and confirm. This requests a normal Civil 3D session on the operator computer. It may allow edits. FileMapMD checks the linked version, size and modification time before launch. When Civil 3D is unavailable, **Copy path for Civil 3D** remains available. Downloading a single stored copy does not include neighboring files.

## Optional Civil 3D 2025 palette

The pilot add-in targets 64-bit Civil 3D 2025 and .NET 8. It has been compiled against the AutoCAD 2025 managed assemblies. Its in-host commands still require verification on a licensed workstation.

1. Start the local FileMapMD operator console on port 8765 on the same workstation. The palette is intended for an authorized operator with full catalog access. Do not expose the operator API on the network.
2. In Civil 3D use **NETLOAD** to select `cad\bin\Palette\Sitefile.Palette.dll` from an approved installation location. Follow your organization's add-in policy and keep Autodesk's security settings enabled.
3. Run **FILEMAPMD** (or the legacy **FILEMAP** / **SITEFILE** commands). Search for an address, project, sheet or filename. The palette shows up to 60 available linked drawings. Narrow the search for additional results. Confirm the path to open the original read-only.
4. Run **FILEMAPMDCHECK** (or **FILEMAPCHECK** / **SITEFILECHECK**) with a drawing active. Review the command history for loaded Xref status, model-space Civil references, their source paths when available, and broken or stale objects. The command uses the installed Civil runtime's [reference status](https://help.autodesk.com/cloudhelp/2026/ENU/Civil3D-API/files/html/fe81e385-4784-0d7e-5f43-62b35e998727.htm) and [shortcut information](https://help.autodesk.com/cloudhelp/2026/ENU/Civil3D-API/files/html/ee4620c2-a97a-1f4c-053e-5cf7e2c67d45.htm) when exposed. It does not repair or synchronize anything. It examines up to 100,000 top-level model-space objects and lists up to 200 entries per category. Check Prospector for nested objects, proxies and unsupported types.

### Build and verify on another computer

Run **Setup CAD tools.cmd** from the repository with the .NET 8 SDK and NuGet access. This builds the reader and palette using locked package versions. Build outputs in `cad\bin` are excluded from Git. The add-in does not bundle Autodesk runtime assemblies. Keep the reader's files together. Run `python -B -m unittest tests.test_cad -v` after building.

On a Civil 3D workstation, first use a disposable copy of a known project. Compare the preview, title block and revision labels with the originals. Test the palette opening a drawing read-only, then compare **FILEMAPMDCHECK** with the Xref manager and Prospector for a working shortcut, a broken reference and an outdated source. Verify a changed file is refused until rescanned. Verify the original drawings remain untouched by inspection.
