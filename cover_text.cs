using System;
using System.IO;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Collections.Generic;

class CoverLayout
{
    static Bitmap source, dest; static int w, h;
    static bool[] mask;
    static Graphics g;
    static Color C(int rgb) { return Color.FromArgb(255, (rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255); }
    static void Mask(int x, int y, int width, int height, int radius)
    {
        for (int j = Math.Max(0, y); j < Math.Min(h, y + height); j++) for (int i = Math.Max(0, x); i < Math.Min(w, x + width); i++)
            {
                int a = Math.Max(0, Math.Max(x + radius - i, i - x - width + radius));
                int b = Math.Max(0, Math.Max(y + radius - j, j - y - height + radius));
                if (a * a + b * b <= radius * radius) mask[j * w + i] = true;
            }
    }
    static int[] Blur(int[] src, int r, bool transpose)
    {
        int[] result = new int[src.Length];
        int a = transpose ? h : w, b = transpose ? w : h, s = transpose ? w : 1, t = transpose ? 1 : w;
        for (int j = 0; j < b; j++)
        {
            int p = j * t; int sum = src[p] * (r + 1);
            for (int k = 1; k <= r; k++) sum += src[p + s * k];
            for (int i = 0; i < a; i++)
            {
                result[p + s * i] = (sum + r) / (2 * r + 1);
                sum += src[p + s * Math.Min(a - 1, i + r + 1)] - src[p + s * Math.Max(0, i - r)];
            }
        }
        return result;
    }
    static int[] soften(int[] a, int r) { for (int i = 0; i < 3; i++) a = Blur(Blur(a, r, false), r, true); return a; }
    static int[] pixels(Bitmap bm)
    {
        var rect = new Rectangle(0, 0, w, h); var bits = bm.LockBits(rect, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        int[] a = new int[w * h]; System.Runtime.InteropServices.Marshal.Copy(bits.Scan0, a, 0, w * h);
        bm.UnlockBits(bits); return a;
    }
    static void put(Bitmap bm, int[] a)
    {
        var bits = bm.LockBits(new Rectangle(0, 0, w, h), ImageLockMode.WriteOnly, PixelFormat.Format32bppArgb);
        System.Runtime.InteropServices.Marshal.Copy(a, 0, bits.Scan0, w * h); bm.UnlockBits(bits);
    }
    // Fill only the areas explicitly marked by the editor.
    static Bitmap Restore()
    {
        int n = w * h; int[] color = pixels(source), outpix = (int[])color.Clone();
        var areas = new List<int>();
        int[] ratio = new int[n]; for (int i = 0; i < n; i++) if (mask[i]) { areas.Add(i); ratio[i] = 255; }
        var edge = soften(ratio, 2);
        foreach (int p in areas) outpix[p] = unchecked((int)0xff000000);
        // Smooth harmonic extension from clean neighbouring pixels, including borders.
        for (int sh = 0; sh <= 16; sh += 8)
        {
            var a = new float[n];
            for (int i = 0; i < n; i++) a[i] = (color[i] >> sh) & 255;
            foreach (int p in areas) a[p] = 45;
            for (int step = 64; step >= 1; step /= 2)
            {
                for (int pass = 0; pass < (step == 64 ? 20 : 5); pass++) foreach (int p in areas)
                    {
                        int x = p % w, y = p / w;
                        float v = 0; int count = 0;
                        if (x >= step) { v += a[p - step]; count++; }
                        if (x + step < w) { v += a[p + step]; count++; }
                        if (y >= step) { v += a[p - step * w]; count++; }
                        if (y + step < h) { v += a[p + step * w]; count++; }
                        if (count > 0) a[p] = v / count;
                    }
            }
            foreach (int p in areas)
            {
                float f = Math.Min(1, edge[p] / 237f);
                int v = (int)(a[p] * f + ((color[p] >> sh) & 255) * (1 - f) + .5f);
                outpix[p] |= v << sh;
            }
        }
        Bitmap m = new Bitmap(w, h); put(m, outpix); return m;
    }
    static void Stroke(Graphics canvas, GraphicsPath p, int rgb, float half)
    {
        using (Pen pen = new Pen(C(rgb), 2 * half))
        {
            pen.LineJoin = LineJoin.Round; canvas.DrawPath(pen, p);
        }
    }
    static void Glow(GraphicsPath p, int rgb, int expand, int radius, int alpha, int dy)
    {
        using (var m = new Bitmap(w, h))
        {
            using (var f = Graphics.FromImage(m))
            {
                f.TranslateTransform(0, dy);
                f.FillPath(Brushes.White, p); Stroke(f, p, 0xffffff, expand);
            }
            var a = pixels(m); for (int i = 0; i < a.Length; i++) a[i] = (a[i] >> 24) & 255;
            a = soften(a, radius);
            for (int i = 0; i < a.Length; i++) a[i] = (Math.Min(255, a[i] * alpha / 255) << 24) | rgb;
            put(m, a); g.DrawImageUnscaled(m, 0, 0);
        }
    }
    static void Label(string text, string kind, int x, int y, int width, int height)
    {
        bool serif = kind.StartsWith("serif");
        using (GraphicsPath path = new GraphicsPath(FillMode.Winding))
        {
            var family = new FontFamily(serif ? "Noto Serif SC Black" : "Noto Sans SC Black");
            path.AddString(text, family, 0, 165, new PointF(0, 0), StringFormat.GenericTypographic);
            var b = path.GetBounds();
            float sx = width / b.Width, sy = height / b.Height;
            using (var m = new Matrix(sx, 0, 0, sy, x - b.X * sx, y - b.Y * sy)) path.Transform(m);
            int c = 0xffffff;
            if (kind == "yellow")
            {
                Stroke(g, path, 0xffffff, 10); Stroke(g, path, 0, 6); c = 0xffe50b;
            }
            else if (kind == "red")
            {
                Glow(path, 0, 19, 17, 355, 5); Stroke(g, path, 0, 11); c = 0xff0000;
            }
            else if (kind == "inverse")
            {
                Glow(path, 0, 12, 12, 260, 6); Stroke(g, path, 0xffffff, 12); c = 0xff0000;
            }
            else if (kind == "serifRed")
            {
                Glow(path, 0x533573, 13, 7, 310, 3); Stroke(g, path, 0x100618, 10); Stroke(g, path, 0xffffff, 5); c = 0xe81114;
            }
            else if (kind == "notice")
            {
                Glow(path, 0x4c225f, 14, 8, 360, 0); Stroke(g, path, 0, 10);
            }
            else { Stroke(g, path, 0, kind == "serif" ? 7 : 5.5f); }
            if (kind == "yellow" || kind == "red" || kind == "inverse" || kind == "serifRed")
            {
                using (var brush = new LinearGradientBrush(new Rectangle(x - 3, y - 2, width + 6, height + 4), C(c), C(0x7b0000), 90))
                {
                    ColorBlend cb = new ColorBlend(5);
                    if (kind == "yellow")
                    {
                        cb.Colors = new Color[] { C(0xffd400), C(0xfff024), C(0xffffb9), C(0xfff512), C(0xffb400) };
                        cb.Positions = new float[] { 0, .28f, .46f, .61f, 1 };
                    }
                    else
                    {
                        cb.Colors = new Color[] { C(c), C(c), C(0xeb0000), C(0xc60000), C(0x770000) };
                        cb.Positions = new float[] { 0, .4f, .58f, .8f, 1 };
                    }
                    brush.InterpolationColors = cb; g.FillPath(brush, path);
                }
            }
            else g.FillPath(Brushes.White, path);
        }
    }
    public static void Main(string[] args)
    {
        source = new Bitmap(args[0]); w = source.Width; h = source.Height;
        if (w < 8 || h < 8 || (long)w * h > 18000000) throw new InvalidDataException("Cover dimensions out of range.");
        mask = new bool[w * h];
        var rows = File.ReadAllLines(args[1]);
        foreach (var line in rows)
        {
            string[] s = line.Split(' '); if (s[0] == "mask") Mask(int.Parse(s[1]), int.Parse(s[2]), int.Parse(s[3]), int.Parse(s[4]), int.Parse(s[5]));
        }
        dest = Restore(); g = Graphics.FromImage(dest); g.SmoothingMode = SmoothingMode.AntiAlias;
        foreach (var line in rows)
        {
            if (line == "" || line.StartsWith("mask")) continue;
            string[] s = line.Split(new[] { ' ' }, 6); Label(s[5], s[0], int.Parse(s[1]), int.Parse(s[2]), int.Parse(s[3]), int.Parse(s[4]));
        }
        g.Dispose();
        if (File.Exists(args[2])) throw new IOException("Existing output");
        using (var output = new FileStream(args[2], FileMode.CreateNew))
            dest.Save(output, ImageFormat.Png);
    }
}
