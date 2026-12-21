using ACadSharp;
using ACadSharp.IO;
using ACadSharp.Entities;
using ACadSharp.Tables;
using CSMath;

internal static class Sample
{
    // Embed a thumbnail of the same fictional entities so the example exercises
    // preview extraction as well as the independent linework fallback.
    static DwgPreview Preview(CadDocument doc)
    {
        using var image = new Bitmap(900, 540);
        using var g = Graphics.FromImage(image);
        g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
        g.Clear(System.Drawing.Color.FromArgb(16,46,55));
        using var grid = new Pen(System.Drawing.Color.FromArgb(27,60,71));
        for (int x=0; x<900; x+=30) g.DrawLine(grid,x,0,x,540);
        for (int y=0; y<540; y+=30) g.DrawLine(grid,0,y,900,y);
        foreach (var e in doc.Entities)
        {
            var color = e.Layer.Name switch {
                "C-PROP" => "#ffe39b", "C-ROAD" => "#83d4fd", "C-TOPO" => "#61b9ac",
                "A-WALL" => "#fcfcf5", _ => "#f3ab86" };
            using var pen = new Pen(ColorTranslator.FromHtml(color), 2.4f);
            float X(double x) => 65 + (float)x*3.1f;
            float Y(double y) => 509 - (float)y*3.1f;
            if (e is Line l)
                g.DrawLine(pen,X(l.StartPoint.X),Y(l.StartPoint.Y),X(l.EndPoint.X),Y(l.EndPoint.Y));
            if (e is Circle c)
            {
                float r=(float)c.Radius*3.1f;
                g.DrawEllipse(pen,X(c.Center.X)-r,Y(c.Center.Y)-r,r*2,r*2);
            }
        }
        using var png = new MemoryStream();
        image.Save(png, System.Drawing.Imaging.ImageFormat.Png);
        return new DwgPreview(DwgPreview.PreviewType.Png, Array.Empty<byte>(), png.ToArray());
    }

    public static void Write()
    {
        var doc = new CadDocument(ACadVersion.AC1032);
        doc.SummaryInfo.Title = "Heron Cove · Grading exhibit";
        doc.SummaryInfo.Author = "Fictional survey team";
        doc.SummaryInfo.RevisionNumber = "B";
        doc.SummaryInfo.Properties["Job"] = "26-0182";
        var layer = Layer.Default;
        void Path(string name, params (double x,double y)[] pts)
        {
            layer = doc.Layers.FirstOrDefault(l => l.Name == name);
            if (layer == null) { layer = new Layer(name); doc.Layers.Add(layer); }
            for (int i = 1; i < pts.Length; i++)
                doc.Entities.Add(new Line(new XYZ(pts[i-1].x,pts[i-1].y,0),
                    new XYZ(pts[i].x,pts[i].y,0)) { Layer = layer });
        }
        Path("C-PROP",(16,17),(31,129),(107,153),(216,119),(227,35),(16,17));
        Path("C-ROAD",(1,9),(230,28),(248,26));
        Path("C-ROAD",(1,0),(230,19),(248,17));
        for (int i = 0; i < 5; i++)
        {
            int d = i * 7;
            Path("C-TOPO",(32,88+d),(55,92+d),(78,97+d),(106,99+d),(132,94+d),(173,80+d),(216,75+d));
        }
        Path("A-WALL",(72,44),(72,85),(99,85),(99,94),(140,94),(140,78),(158,78),(158,48),(72,44));
        Path("A-WALL",(72,44),(92,65),(135,67),(158,48));
        Path("A-WALL",(72,85),(92,65));
        Path("A-WALL",(140,94),(135,67));
        Path("C-DRIVE",(132,20),(132,46));
        Path("C-DRIVE",(155,22),(155,48));
        foreach (var p in new[]{new XYZ(50,56,0),new XYZ(185,60,0),new XYZ(170,115,0)})
            doc.Entities.Add(new Circle(p,7){ Layer=layer });
        var title = new BlockRecord("CIVIL_TITLE");
        doc.BlockRecords.Add(title);
        title.Entities.Add(new AttributeDefinition { Tag="SHEET", Value="C-402", Height=3 });
        title.Entities.Add(new AttributeDefinition { Tag="PROJECT", Value="Heron Cove",
            InsertPoint = new XYZ(0,5,0), Height=3 });
        var insert = new Insert(title) { InsertPoint = new XYZ(45,30,0) };
        doc.Entities.Add(insert);
        var baseMap = new BlockRecord("Survey_Base", @".\Survey_Base.dwg", false);
        doc.BlockRecords.Add(baseMap);
        doc.Entities.Add(new Insert(baseMap));
        doc.Entities.Add(new TextEntity("FICTIONAL DEMO - NOT FOR CONSTRUCTION")
            { InsertPoint=new XYZ(30,20,0), Height=3 });
        using var data = new MemoryStream();
        using var writer = new DwgWriter(data, doc);
        writer.Preview = Preview(doc);
        writer.Write();
        Console.OpenStandardOutput().Write(data.ToArray());
    }
}
