// Isolated reader. No external drawing paths, shell handlers or references are opened.
using ACadSharp;
using ACadSharp.Entities;
using ACadSharp.IO;
using ACadSharp.Tables;
using CSMath;
using System.Drawing.Imaging;
using System.Text;
using System.Text.Json;

internal static class Program
{
    static int Main(string[] args)
    {
        try
        {
            Encoding.RegisterProvider(CodePagesEncodingProvider.Instance);
            if (args.Length != 1) return 2;
            if (args[0] == "sample")
            {
                Sample.Write();
                return 0;
            }
            if (args[0] != "dwg" && args[0] != "dxf") return 2;
            using var data = new MemoryStream();
            using var input = Console.OpenStandardInput();
            var buf = new byte[65536];
            int n;
            while ((n = input.Read(buf)) > 0)
            {
                if (data.Length + n > 128L * 1024 * 1024) return 3;
                data.Write(buf, 0, n);
            }
            byte[] bytes = data.ToArray();
            string png = args[0] == "dwg" ? Thumbnail(bytes) : null;
            using var stream = new MemoryStream(bytes, false);
            CadDocument doc = args[0] == "dwg"
                ? DwgReader.Read(stream, new DwgReaderConfiguration { ReadSummaryInfo = true })
                : DxfReader.Read(stream);
            JsonSerializer.Serialize(Console.OpenStandardOutput(), new Report().Inspect(doc, png));
            return 0;
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e.GetType().Name);
            return 1;
        }
    }

    static string Thumbnail(byte[] bytes)
    {
        try
        {
            using var reader = new DwgReader(new MemoryStream(bytes, false));
            var preview = reader.ReadPreview();
            if (preview?.RawImage == null || preview.RawImage.Length > 4_000_000) return null;
            var raw = preview.RawImage;
            if (preview.Code == DwgPreview.PreviewType.Bmp && raw.Length >= 40 && raw[0] != 'B')
            {
                // DIBs lack the 14-byte BMP file header.
                int bits = BitConverter.ToUInt16(raw, 14);
                int palette = BitConverter.ToInt32(raw, 32);
                if (bits <= 8 && palette == 0) palette = 1 << bits;
                using var bmp = new MemoryStream();
                using var w = new BinaryWriter(bmp);
                w.Write((ushort)0x4d42);
                w.Write(raw.Length + 14);
                w.Write(0);
                w.Write(14 + BitConverter.ToInt32(raw) + palette * 4);
                w.Write(raw);
                raw = bmp.ToArray();
            }
            if (raw.Length < 26) return null;
            int width, height;
            if (raw[0] == 137 && raw[1] == 'P')
            {
                width = System.Buffers.Binary.BinaryPrimitives.ReadInt32BigEndian(raw.AsSpan(16));
                height = System.Buffers.Binary.BinaryPrimitives.ReadInt32BigEndian(raw.AsSpan(20));
            }
            else if (raw[0] == 'B' && raw[1] == 'M')
            {
                width = BitConverter.ToInt32(raw, 18);
                height = Math.Abs(BitConverter.ToInt32(raw, 22));
            }
            else return null;
            if (width < 1 || height < 1 || width > 2048 || height > 2048) return null;
            using var src = new MemoryStream(raw);
            using var image = new Bitmap(src);
            using var output = new MemoryStream();
            image.Save(output, ImageFormat.Png);
            return output.Length < 1500000 ? Convert.ToBase64String(output.ToArray()) : null;
        }
        catch { return null; }  // Optional embedded preview, fall back to linework.
    }
}

sealed class Report
{
    const int Limit = 8000;
    readonly List<double[]> segments = new();
    readonly List<object> references = new();
    readonly List<object> attributes = new();
    readonly HashSet<string> text = new(StringComparer.OrdinalIgnoreCase);
    readonly List<string> layers = new();
    readonly List<int> colors = new();
    int color;
    bool limited;

    static string Clean(string value, int limit = 256)
    {
        if (value == null) return "";
        return value[..Math.Min(limit, value.Length)].Replace('\0', ' ').Trim();
    }

    void Segment(double x, double y, double u, double v)
    {
        if (segments.Count >= Limit) { limited = true; return; }
        var line = new[] { x, y, u, v };
        if (line.All(v => double.IsFinite(v) && Math.Abs(v) < 1e12))
        {
            segments.Add(line);
            colors.Add(color);
        }
    }

    void PathLines(IEnumerable<(double x,double y)> points, bool closed)
    {
        (double x, double y)? last = null, first = null;
        foreach (var p in points)
        {
            first ??= p;
            if (last is { } q) Segment(q.x, q.y, p.x, p.y);
            last = p;
            if (segments.Count >= Limit) { limited = true; return; }
        }
        if (closed && last is { } a && first is { } b) Segment(a.x, a.y, b.x, b.y);
    }

    void Trace(Entity e)
    {
        if (segments.Count >= Limit || e.IsInvisible || e.Layer?.IsOn == false) return;
        color = Math.Max(0, layers.IndexOf(Clean(e.Layer?.Name))) % 6;
        switch (e)
        {
            case Line l:
                Segment(l.StartPoint.X,l.StartPoint.Y,l.EndPoint.X,l.EndPoint.Y);
                break;
            case LwPolyline lw:
                PathLines(lw.Vertices.Select(v => (v.Location.X,v.Location.Y)), lw.IsClosed);
                break;
            case Polyline2D p:
                PathLines(p.Vertices.Select(v => (v.Location.X,v.Location.Y)),p.IsClosed);
                break;
            case Polyline3D p:
                PathLines(p.Vertices.Select(v => (v.Location.X,v.Location.Y)),p.IsClosed);
                break;
            case Circle c:
                double start = c is Arc a ? a.StartAngle : 0;
                double sweep = c is Arc arc ? arc.Sweep : 2 * Math.PI;
                PathLines(Enumerable.Range(0,49).Select(i =>
                    (c.Center.X + c.Radius * Math.Cos(start + sweep * i / 48),
                     c.Center.Y + c.Radius * Math.Sin(start + sweep * i / 48))), false);
                break;
        }
    }

    void Note(string s)
    {
        if (text.Count >= 300) { limited = true; return; }
        s = Clean(s, 360);
        if (s.Length > 0) text.Add(s);
    }

    void Reference(string kind, string name, string path)
    {
        if (references.Count >= 128) { limited = true; return; }
        if (!string.IsNullOrWhiteSpace(path))
            references.Add(new { kind, name = Clean(name), path = Clean(path, 2048) });
    }

    public object Inspect(CadDocument doc, string png)
    {
        var s = doc.SummaryInfo ?? new CadSummaryInfo();
        var properties = new Dictionary<string, string> {
            ["Title"] = Clean(s.Title), ["Subject"] = Clean(s.Subject), ["Author"] = Clean(s.Author),
            ["Last saved by"] = Clean(s.LastSavedBy), ["Revision"] = Clean(s.RevisionNumber),
            ["Keywords"] = Clean(s.Keywords), ["Comments"] = Clean(s.Comments)
        };
        foreach (var pair in s.Properties.Take(40)) properties["Custom · " + Clean(pair.Key)] = Clean(pair.Value);
        layers.AddRange(doc.Layers.Take(200).Select(l => Clean(l.Name)));
        foreach (var block in doc.BlockRecords)
        {
            var b = block.BlockEntity;
            if (b != null) Reference(b.Flags.HasFlag(ACadSharp.Blocks.BlockTypeFlags.XRefOverlay)
                ? "Overlay" : "Xref", block.Name, b.XRefPath);
            foreach (var entity in block.Entities)
            {
                if (block == doc.ModelSpace) Trace(entity);
                if (entity is TextEntity t && entity is not AttributeDefinition) Note(t.Value);
                if (entity is MText m) Note(m.PlainText);
                if (entity is Insert ins)
                {
                    foreach (var att in ins.Attributes)
                    {
                        if (attributes.Count >= 150) { limited = true; break; }
                        attributes.Add(new { block = Clean(ins.Block?.Name), tag = Clean(att.Tag), value = Clean(att.Value) });
                    }
                }
            }
        }
        if (doc.ImageDefinitions != null)
            foreach (var im in doc.ImageDefinitions) Reference("Image", im.Name, im.FileName);
        if (doc.PdfDefinitions != null)
            foreach (var pdf in doc.PdfDefinitions) Reference("PDF", pdf.Name, pdf.File);
        return new {
            version = doc.Header.Version.ToString(), units = doc.Header.InsUnits.ToString(),
            properties, attributes, text, layers, references, segments, colors, png,
            limited = limited || segments.Count >= Limit || doc.Layers.Count > 200,
            entities = doc.Entities.Count
        };
    }
}
