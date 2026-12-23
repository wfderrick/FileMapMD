using System;
using Drawing = Sitefile.Catalog.Drawing;
using System.Drawing;
using System.Threading.Tasks;
using System.Windows.Forms;
using Autodesk.AutoCAD.ApplicationServices;
using Autodesk.AutoCAD.DatabaseServices;
using Autodesk.AutoCAD.Runtime;
using Autodesk.AutoCAD.Windows;
using Host = Autodesk.AutoCAD.ApplicationServices.Core.Application;

[assembly: CommandClass(typeof(Sitefile.Commands))]

namespace Sitefile;

public sealed class Commands
{
    static PaletteSet palette;

    [CommandMethod("FILEMAPMD", CommandFlags.Session)]
    [CommandMethod("FILEMAP", CommandFlags.Session)]
    [CommandMethod("SITEFILE", CommandFlags.Session)]
    public void Show()
    {
        if (palette == null)
        {
            palette = new PaletteSet("FileMapMD", new Guid("DA113AD1-925B-4FE9-925A-70433540D407"))
            {
                MinimumSize = new Size(320, 360), Size = new Size(430, 580),
                Style = PaletteSetStyles.ShowCloseButton | PaletteSetStyles.ShowAutoHideButton
            };
            palette.Add("Drawings", new SearchPanel());
        }
        palette.Visible = true;
    }

    // Civil object types come from the installed release's AeccDbMgd. Do not ship or
    // load a second copy of that assembly. Standard AutoCAD proxy objects are skipped.
    static object Property(object entity, string key)
    {
        try { return entity.GetType().GetProperty(key)?.GetValue(entity); }
        catch (System.Exception) { return null; }
    }

    static (string description, bool? exists) Shortcut(DBObject entity)
    {
        try
        {
            using var info = entity.GetType().GetMethod("GetReferenceInfo", Type.EmptyTypes)
                ?.Invoke(entity, null) as IDisposable;
            if (info != null)
            {
                var name = Property(info, "Name");
                var source = Property(info, "SourceDrawing");
                return ($"\n  Shortcut {name}  {source}", Property(info, "IsSourceDrawingExistent") as bool?);
            }
        }
        catch (System.Exception) { /* A Civil reference may not expose a shortcut key. */ }
        return ("", null);
    }

    [CommandMethod("FILEMAPMDCHECK", CommandFlags.Modal)]
    [CommandMethod("FILEMAPCHECK", CommandFlags.Modal)]
    [CommandMethod("SITEFILECHECK", CommandFlags.Modal)]
    public void Check()
    {
        var doc = Host.DocumentManager.MdiActiveDocument;
        if (doc == null) return;
        var editor = doc.Editor;
        int xrefs = 0, civil = 0, checkedObjects = 0, errors = 0, proxies = 0;
        try
        {
            using var tx = doc.Database.TransactionManager.StartOpenCloseTransaction();
            var blocks = (BlockTable)tx.GetObject(doc.Database.BlockTableId, OpenMode.ForRead);
            editor.WriteMessage("\nFileMapMD drawing check • " + doc.Name);
            foreach (ObjectId id in blocks)
            {
                var rec = (BlockTableRecord)tx.GetObject(id, OpenMode.ForRead);
                if (!rec.IsFromExternalReference && !rec.IsFromOverlayReference) continue;
                xrefs++;
                if (xrefs <= 200)
                    editor.WriteMessage($"\nXref [{rec.XrefStatus}] {rec.Name}  {rec.PathName}");
            }
            var model = (BlockTableRecord)tx.GetObject(blocks[BlockTableRecord.ModelSpace], OpenMode.ForRead);
            foreach (ObjectId id in model)
            {
                if (++checkedObjects > 100000) break;
                try
                {
                    var name = id.ObjectClass.DxfName;
                    if (name.IndexOf("PROXY", StringComparison.OrdinalIgnoreCase) >= 0) proxies++;
                    if (!name.StartsWith("AECC", StringComparison.OrdinalIgnoreCase)) continue;
                    var obj = tx.GetObject(id, OpenMode.ForRead);
                    if (Property(obj, "IsReferenceObject") is not true) continue;
                    civil++;
                    var valid = Property(obj, "IsReferenceValid") as bool?;
                    var exists = Property(obj, "IsReferencedSourceExisting") as bool?;
                    var stale = Property(obj, "IsReferenceStale") as bool?;
                    var shortcut = Shortcut(obj);
                    var state = valid == false || exists == false || shortcut.exists == false ? "Broken" :
                        stale == true ? "Stale" : valid == true && exists == true && stale == false ?
                        "Current" : "Unknown";
                    if (civil <= 200)
                        editor.WriteMessage($"\nCivil reference [{state}] {name}  {Property(obj, "Name")}  ({id.Handle}){shortcut.description}");
                }
                catch (System.Exception) { errors++; }
            }
            editor.WriteMessage($"\n{xrefs} Xrefs, {civil} model-space Civil references, {proxies} proxies, {errors} unreadable objects.");
            if (checkedObjects > 100000 || civil > 200 || xrefs > 200)
                editor.WriteMessage("\nPartial listing. Limit of 100,000 model objects and 200 entries per category.");
            editor.WriteMessage("\nCheck Prospector for nested references, data shortcuts and other project dependencies.");
        }
        catch (System.Exception)
        {
            editor.WriteMessage("\nFileMapMD could not finish checking this drawing. Review it in Prospector.");
        }
    }
}

internal sealed class SearchPanel : UserControl
{
    readonly TextBox query = new() { PlaceholderText = "Address, job, sheet, filename…", MaxLength = 300 };
    readonly ListBox results = new() { IntegralHeight = false, HorizontalScrollbar = true };
    readonly Label status = new() { Text = "Search the local FileMapMD operator console.", AutoEllipsis = true };
    readonly TextBox details = new() { ReadOnly = true, Multiline = true, ScrollBars = ScrollBars.Vertical };
    readonly Button find = new() { Text = "Search drawings" };
    readonly Button open = new() { Text = "Open original read-only", Enabled = false };

    public SearchPanel()
    {
        Dock = DockStyle.Fill;
        var layout = new TableLayoutPanel { Dock = DockStyle.Fill, Padding = new Padding(8), ColumnCount = 1 };
        void Row(Control c, int h)
        {
            c.Dock = DockStyle.Fill;
            layout.RowStyles.Add(new RowStyle(h == 0 ? SizeType.Percent : SizeType.Absolute, h == 0 ? 100 : h));
            layout.Controls.Add(c, 0, layout.RowCount++);
        }
        Row(query, 34); Row(find, 37); Row(status, 36); Row(results, 0); Row(details, 97); Row(open, 39);
        Controls.Add(layout);
        find.Click += async (_, _) => await Search();
        query.KeyDown += (_, e) => {
            if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; find.PerformClick(); }
        };
        results.SelectedIndexChanged += (_, _) => {
            var d = results.SelectedItem as Drawing;
            open.Enabled = d != null;
            details.Text = d == null ? "" : $"{d.Title}\r\n{d.Address}  {d.Job}\r\n{d.Path}";
        };
        open.Click += async (_, _) => await Open();
    }

    async Task Search()
    {
        find.Enabled = false;
        results.Items.Clear();
        details.Clear();
        open.Enabled = false;
        status.Text = "Searching…";
        try
        {
            var response = await Catalog.Search(query.Text);
            results.Items.AddRange(response.Items);
            status.Text = response.Total > 60 ? $"First 60 of {response.Total}. Narrow your search." :
                $"{response.Total} linked drawings";
        }
        catch (System.Exception) { status.Text = "Start FileMapMD on this PC on port 8765."; }
        finally { find.Enabled = true; }
    }

    async Task Open()
    {
        if (results.SelectedItem is not Drawing d) return;
        find.Enabled = open.Enabled = results.Enabled = false;
        try
        {
            var file = await Catalog.GetOriginal(d);
            if (MessageBox.Show(this, "Open this original read-only?\n\n" + file, "FileMapMD",
                MessageBoxButtons.OKCancel, MessageBoxIcon.Question) != DialogResult.OK) return;
            Host.DocumentManager.Open(file, true);
            status.Text = "Use FILEMAPMDCHECK to review references.";
        }
        catch (System.Exception) { status.Text = "Cannot open. Check the source, rescan and search again."; }
        finally { find.Enabled = open.Enabled = results.Enabled = true; }
    }
}
