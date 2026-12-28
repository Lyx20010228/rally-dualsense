using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Windows;
using System.Windows.Media;

namespace RallyDS {
    // 原生矢量仪表，按窗口分辨率重绘。没有浏览器或外部图像依赖。
    class Instrument : FrameworkElement {
        protected Brush ColorOf(string key) { return (Brush)FindResource(key); }
        protected Pen Stroke(string key, double width) {
            var p = new Pen(ColorOf(key), width) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round, LineJoin = PenLineJoin.Round };
            return p;
        }
    }

    sealed class Meter : Instrument {
        public int Value;
        public string Tone;
        protected override void OnRender(DrawingContext c) {
            int n = Math.Max(14, (int)(ActualWidth / 7));
            double step = ActualWidth / n;
            for (int i = 0; i < n; i++) {
                c.DrawRoundedRectangle(ColorOf(i * 100 < n * Value ? Tone : "Track"), null,
                    new Rect(Math.Round(i * step), 1, Math.Max(1, Math.Round((i + 1) * step) - Math.Round(i * step) - 2), 6), 1, 1);
            }
        }
    }

    sealed class TelemetryChart : Instrument {
        struct PointPair { public double At; public int Gas, Brake; }
        readonly List<PointPair> points = new List<PointPair>();
        readonly Stopwatch watch = Stopwatch.StartNew();
        string segment = "";
        public void Sample(string source, bool valid, int gas, int brake) {
            double now = watch.Elapsed.TotalSeconds;
            if (source != segment || !valid || (points.Count > 0 && now - points[points.Count-1].At > .4)) {
                points.Clear();
                segment = source;
            }
            if (valid) points.Add(new PointPair { At=now, Gas=gas, Brake=brake });
            while (points.Count > 0 && now - points[0].At > 6.25) points.RemoveAt(0);
            InvalidateVisual();
        }
        protected override void OnRender(DrawingContext d) {
            double w = ActualWidth - 1, h = ActualHeight - 10;
            if (w < 10 || h < 1) return;
            d.PushTransform(new TranslateTransform(.5,4.5));
            for (int i = 0; i < 13; i++) {
                double x = Math.Floor(i * w / 12);
                d.DrawLine(Stroke(i % 2 == 0 ? "Grid" : "GridFaint",1), new Point(x,0),new Point(x,h));
            }
            for (int i = 0; i <= 4; i++) {
                double y = Math.Floor(i * h / 4);
                d.DrawLine(Stroke(i % 2 == 0 ? "Grid" : "GridFaint",1),new Point(0,y),new Point(w,y));
            }
            if (points.Count >= 2) {
                d.PushClip(new RectangleGeometry(new Rect(-1,-3,w+2,h+6)));
                double right = points[points.Count-1].At;
                for (int side = 0; side <= 1; side++) {
                    string key = side == 0 ? "Accent" : "Amber";
                    Color baseColor = ((SolidColorBrush)ColorOf(key)).Color;
                    var fill = new LinearGradientBrush(Color.FromArgb(56,baseColor.R,baseColor.G,baseColor.B),
                        Color.FromArgb(4,baseColor.R,baseColor.G,baseColor.B),new Point(0,0),new Point(0,1));
                    var geom = new StreamGeometry();
                    double start = w - (right - points[0].At) / 6 * w;
                    Point last = new Point();
                    bool visible = false;
                    using (var f = geom.Open()) {
                        f.BeginFigure(new Point(start,h),true,false);
                        for (int i=0; i < points.Count; i++) {
                            var item = points[i];
                            int v = side == 0 ? item.Gas : item.Brake;
                            visible |= v != 0;
                            last = new Point(w - (right-item.At)/6*w, h*(1-v*.01));
                            f.LineTo(last,i!=0,true);
                        }
                        f.LineTo(new Point(w,h),false,false);
                    }
                    if (visible) {
                        d.DrawGeometry(fill,Stroke(key,2.1),geom);
                        d.DrawEllipse(ColorOf(key),null,last,2.8,2.8);
                    }
                }
                d.Pop();
            }
            d.Pop();
        }
    }

    sealed class PadArt : Instrument {
        public bool Connected;
        public int Gas, Brake;
        static readonly Geometry DsBody = Geometry.Parse("M14,21 C16,12 23,7 32,8 L79,8 Q94,6 99,23 Q110,52 107,65 C106,73 100,75 94,70 L75,53 Q70,50 64,51 H46 C39,50 31,61 21,70 Q7,79 5,64 C3,53 8,33 14,21Z");
        static readonly Geometry Stripe = Geometry.Parse("M18,17 Q25,9 35,11 L43,26 Q55,29 69,26 L77,11 Q86,9 94,17 L82,26 C78,32 84,40 89,46 L92,61 76,50 57,46 37,50 20,62 C25,50 31,35 27,27Z");
        protected override void OnRender(DrawingContext d) {
            double s = Math.Min(ActualWidth / 112, ActualHeight / 78);
            d.PushTransform(new TranslateTransform((ActualWidth-112*s)/2,(ActualHeight-78*s)/2));
            d.PushTransform(new ScaleTransform(s,s));
            string line = Connected ? "Accent" : "Muted";
            for (int i=0;i<2;i++) {
                d.DrawRoundedRectangle(ColorOf((i==0?Brake:Gas) > 4 && Connected ? "Accent" : "Rule"),Stroke(line,1.65),new Rect(i==0?20:71,4,20,10),4,4);
            }
            d.DrawGeometry(ColorOf("Pad"),Stroke("Secondary",1.9),DsBody);
            d.DrawGeometry(ColorOf("Side"),null,Stripe);
            d.DrawGeometry(ColorOf("Control"),Stroke(line,1.6),Geometry.Parse("M39,12 L73,12 69,27 Q56,30 43,27Z"));
            d.DrawLine(Stroke(line,2),new Point(52,37),new Point(60,37));
            d.DrawLine(Stroke("Secondary",2),new Point(43,31),new Point(45,31));
            d.DrawLine(Stroke("Secondary",2),new Point(67,31),new Point(69,31));
            foreach (Point p in new[]{new Point(40,43),new Point(72,43)}) {
                d.DrawEllipse(ColorOf("Side"),Stroke("Muted",1.4),p,9,9);
                d.DrawEllipse(ColorOf("Control"),Stroke("Secondary",1.4),p,5.6,5.6);
            }
            Point cross=new Point(26,26);
            d.DrawLine(Stroke("Side",6.3),new Point(cross.X-5,cross.Y),new Point(cross.X+5,cross.Y));
            d.DrawLine(Stroke("Side",6.3),new Point(cross.X,cross.Y-5),new Point(cross.X,cross.Y+5));
            d.DrawLine(Stroke("Secondary",3.9),new Point(cross.X-5,cross.Y),new Point(cross.X+5,cross.Y));
            d.DrawLine(Stroke("Secondary",3.9),new Point(cross.X,cross.Y-5),new Point(cross.X,cross.Y+5));
            foreach (Point p in new[]{new Point(85,19),new Point(85,33),new Point(78,26),new Point(92,26)})
                d.DrawEllipse(ColorOf("Side"),Stroke(p.Y==33 ? line : "Secondary",1.7),p,2.8,2.8);
            d.Pop(); d.Pop();
        }
    }
}
