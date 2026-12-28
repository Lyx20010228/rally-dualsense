using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shell;
using System.Windows.Threading;
using Forms = System.Windows.Forms;
using Dict = System.Collections.Generic.Dictionary<string, object>;

[assembly: AssemblyTitle("RallyDS")]
[assembly: AssemblyDescription("RallyDS 桌面控制台")]
[assembly: AssemblyProduct("RallyDS")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.8")]

namespace RallyDS {
    static class Program {
        [STAThread]
        static int Main() {
            const string instance = @"Local\RallyDS.Native.Console";
            bool first;
            using (var mutex = new Mutex(true, instance, out first))
            using (var focus = new EventWaitHandle(false, EventResetMode.AutoReset, instance+".Focus")) {
                if (!first) { focus.Set(); return 0; }
                try {
                    var app = new Application { ShutdownMode=ShutdownMode.OnMainWindowClose };
                    var ui = new Studio(focus);
                    app.MainWindow = ui.Window;
                    return app.Run(ui.Window);
                } catch (Exception ex) {
#if RALLYQA
                    File.WriteAllText("qa-error.log",ex.ToString());
#else
                    MessageBox.Show("RallyDS 无法启动。\n" + ex.Message, "RallyDS", MessageBoxButton.OK,MessageBoxImage.Error);
#endif
                    return 1;
                } finally { mutex.ReleaseMutex(); }
            }
        }
    }

    sealed class Link : IDisposable {
        readonly JavaScriptSerializer serialize = new JavaScriptSerializer();
        readonly JavaScriptSerializer parse = new JavaScriptSerializer();
        readonly Process child = new Process();
        readonly Stopwatch last = Stopwatch.StartNew();
        readonly object sync = new object();
        volatile bool ended;
        Dict latest;
        int seq;
        public bool Dead { get { return ended; } }
        public bool Stale { get { lock(sync) return last.Elapsed.TotalSeconds>7; } }
        public int Sent { get { return seq; } }
        public Dict Take() {
            lock(sync) {
                var next=latest;
                latest=null;
                return next;
            }
        }
        public Link() {
            string cwd = AppDomain.CurrentDomain.BaseDirectory;
            var start = new ProcessStartInfo {
                FileName = Path.Combine(cwd,"runtime","RallyEngine.exe"), WorkingDirectory = cwd,
                UseShellExecute=false, CreateNoWindow=true, WindowStyle=ProcessWindowStyle.Hidden,
                RedirectStandardOutput=true, RedirectStandardInput=true, RedirectStandardError=true,
                StandardOutputEncoding=new UTF8Encoding(false), StandardErrorEncoding=new UTF8Encoding(false)
            };
            child.StartInfo=start;
            child.OutputDataReceived += delegate(object sender,DataReceivedEventArgs e) {
                if (e.Data==null) { ended=true; return; }
                if (!e.Data.StartsWith("@RDS ",StringComparison.Ordinal)) return;
                try {
                    var state=parse.Deserialize<Dict>(e.Data.Substring(5));
                    lock(sync) { latest=state; last.Restart(); }
                } catch(ArgumentException) {} catch(InvalidOperationException) {}
            };
            child.ErrorDataReceived += delegate {};
            try {
                child.Start();
                child.BeginOutputReadLine();
                child.BeginErrorReadLine();
            } catch (System.ComponentModel.Win32Exception) { ended=true; }
        }
        public void Send(string cmd,object value=null,string key=null,string name=null) {
            if (ended) return;
            string json=serialize.Serialize(new {cmd=cmd,value=value,key=key,name=name,id=++seq});
            try { child.StandardInput.WriteLine(json); child.StandardInput.Flush(); }
            catch (IOException) {ended=true;} catch (InvalidOperationException) {ended=true;}
        }
        public void Dispose() {
            try {
                if (!ended) Send("quit");
                child.StandardInput.Close();
                // 先让设备线程发送零值，禁止强杀持有扳机的进程。
                if (!child.WaitForExit(4000)) ended=true;
            } catch (InvalidOperationException) {} catch (IOException) {}
            child.Dispose();
        }
    }

    sealed partial class Studio {
        public readonly Window Window;
        readonly Link link;
        readonly DispatcherTimer timer;
        readonly Forms.NotifyIcon tray;
        readonly Stopwatch uptime = Stopwatch.StartNew();
        readonly EventWaitHandle focus;
        Dict state = new Dict();
        static readonly string[] games = {"wrc7","wrc9","dr2"};
        static readonly string[] paramsList = {"rt","lt","left","right","road","hits"};
        static readonly string[] presets = {"light","normal","sport","custom"};
        static readonly Dictionary<string,string> names = new Dictionary<string,string> {
            {"wrc7","WRC 7"},{"wrc9","WRC 9"},{"dr2","DiRT Rally 2.0"},
            {"light","轻柔"},{"normal","标准"},{"sport","强劲"},{"custom","自定义"}
        };
        static readonly Dictionary<string,string> appIds = new Dictionary<string,string> {
            {"wrc7","621830"},{"wrc9","1267540"},{"dr2","690790"}
        };
        bool updating, day, closing;
        string profile="", toast="";
        double toastUntil, launched;
        string holdToken;
        double holdAt, heartbeat;
        bool held;
        T Find<T>(string name) where T: FrameworkElement { return (T)Window.FindName(name); }
        Button ButtonOf(string name) {return Find<Button>(name);}
        TextBlock Label(string name) { return Find<TextBlock>(name); }
        Brush BrushOf(string key) { return (Brush)Window.FindResource(key); }
        Style StyleOf(string key) { return (Style)Window.FindResource(key); }
        static object Get(Dict d,string key) { object v; return d!=null && d.TryGetValue(key,out v)?v:null; }
        static string Str(Dict d,string key) {return Get(d,key) as string ?? "";}
        static int Num(Dict d,string key) {return Convert.ToInt32(Get(d,key));}
        static bool Flag(Dict d,string key) {return Get(d,key) is bool && (bool)d[key];}
        static bool Contains(Dict d,string key,string name) {
            var list=Get(d,key) as System.Collections.IEnumerable;
            if (list!=null) foreach(object item in list) if (item as string==name) return true;
            return false;
        }
        string S(string key) {return Str(state,key);}
        int I(string key) {return Num(state,key);}
        bool B(string key) {return Flag(state,key);}
        Dict D(string key) {return Get(state,key) as Dict ?? new Dict();}
        void Say(string text,int seconds=4) { toast=text; toastUntil=uptime.Elapsed.TotalSeconds+seconds; DisplayNotice(); }
        void DisplayNotice() {
            string message=uptime.Elapsed.TotalSeconds < toastUntil ? toast : S("notice");
            if (String.IsNullOrEmpty(message)) message=S("error");
            if (link!=null && link.Dead) message="反馈引擎已停止。请确认 runtime 文件夹完整，然后重新打开 RallyDS。";
            else if (link!=null && link.Stale) message="反馈引擎正在等待响应";
            Label("NoticeText").Text=message;
            Find<Border>("Notice").Visibility=String.IsNullOrEmpty(message)?Visibility.Collapsed:Visibility.Visible;
            ButtonOf("Dismiss").Visibility=message==toast || message==S("notice")?Visibility.Visible:Visibility.Collapsed;
        }

        public Studio(EventWaitHandle signal) {
            focus=signal;
            using (Stream xaml = Assembly.GetExecutingAssembly().GetManifestResourceStream("RallyDS.Shell.xaml"))
                Window = (Window)XamlReader.Load(xaml);
            Window.Language=XmlLanguage.GetLanguage("zh-CN");
            WindowChrome.SetWindowChrome(Window, new WindowChrome { CaptionHeight=42,ResizeBorderThickness=new Thickness(6),
                GlassFrameThickness=new Thickness(0), CornerRadius=new CornerRadius(0), UseAeroCaptionButtons=false });
            WindowChrome.SetIsHitTestVisibleInChrome(Find<StackPanel>("Menus"), true);
            WindowChrome.SetIsHitTestVisibleInChrome(Find<StackPanel>("CaptionButtons"), true);
            var area=SystemParameters.WorkArea;
            Window.MinWidth=Math.Min(Window.MinWidth,area.Width);
            Window.MinHeight=Math.Min(Window.MinHeight,area.Height);
            Window.Width=Math.Max(Window.MinWidth,Math.Min(Window.Width,area.Width-30));
            Window.Height=Math.Max(Window.MinHeight,Math.Min(Window.Height,area.Height-38));
            ApplyTheme(LoadDayMode());
            CreateInstruments();
            BuildTrees();
            BuildTuning();
            link = new Link();
            tray = new Forms.NotifyIcon { Text="RallyDS", Icon=System.Drawing.Icon.ExtractAssociatedIcon(Assembly.GetExecutingAssembly().Location) };
            var menu = new Forms.ContextMenuStrip();
            menu.Items.Add("打开 RallyDS",null,delegate { Restore(); });
            menu.Items.Add("暂停 / 恢复反馈",null,delegate { TogglePause(); });
            menu.Items.Add(new Forms.ToolStripSeparator());
            menu.Items.Add("退出并释放手柄",null,delegate { Window.Close(); });
            tray.ContextMenuStrip=menu;
            tray.DoubleClick+=delegate { Restore(); };
            Wire();
            timer=new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(24) };
            timer.Tick+=Tick;
            timer.Start();
            Window.Closing+=delegate {
                if (closing) return;
                closing=true; timer.Stop(); tray.Visible=false; tray.Dispose();
                link.Dispose();
            };
#if RALLYQA
            SetupInspection();
#endif
        }

        static bool LoadDayMode() {
            try {
                var file = new FileInfo(Path.Combine(AppDomain.CurrentDomain.BaseDirectory,"settings.json"));
                if (!file.Exists || file.Length>65536) return false;
                var data = new JavaScriptSerializer().Deserialize<Dict>(File.ReadAllText(file.FullName,Encoding.UTF8));
                return Str(data,"theme")=="light";
            } catch (IOException) {} catch (UnauthorizedAccessException) {}
              catch (ArgumentException) {} catch (InvalidOperationException) {}
            return false;
        }

        void Wire() {
            Window.SizeChanged+=delegate {
                var main=Find<Grid>("Main");
                bool compact=Window.ActualHeight<710;
                int[] heights=compact?new[]{76,0,38,67,0,62,51,114}:new[]{92,0,48,75,0,77,61,135};
                for(int i=0;i<heights.Length;i++) if(heights[i]>0)main.RowDefinitions[i].Height=new GridLength(heights[i]);
                main.Margin=compact?new Thickness(22,0,22,8):new Thickness(27,0,27,15);
            };
            ButtonOf("Min").Click+=delegate { Window.WindowState=WindowState.Minimized; };
            ButtonOf("Max").Click+=delegate { Window.WindowState=Window.WindowState==WindowState.Maximized?WindowState.Normal:WindowState.Maximized; };
            Window.StateChanged+=delegate {
                bool max=Window.WindowState==WindowState.Maximized;
                ButtonOf("Max").Content=max?"\uE923":"\uE922";
                ButtonOf("Max").ToolTip=max?"还原":"最大化";
                Find<Border>("Outer").Margin=max ? new Thickness(7) : new Thickness(0);
            };
            ButtonOf("Close").Click+=delegate { Window.Close(); };
            ButtonOf("Theme").Click+=delegate { ToggleTheme(); };
            ButtonOf("StartGame").Click+=delegate { Launch(); };
            ButtonOf("Pause").Click+=delegate { TogglePause(); };
            var check=ButtonOf("Check");
            check.PreviewMouseLeftButtonDown+=delegate(object o,MouseButtonEventArgs e) {
                e.Handled=true;
                if (!B("checkable") || holdToken!=null || !check.CaptureMouse()) return;
                holdToken=Guid.NewGuid().ToString("N");
                holdAt=uptime.Elapsed.TotalSeconds;
            };
            check.PreviewMouseLeftButtonUp+=delegate(object o,MouseButtonEventArgs e){e.Handled=true;EndHold();};
            check.LostMouseCapture+=delegate { EndHold(); };
            Window.Deactivated+=delegate { EndHold(); };
            ButtonOf("Preview").Click+=delegate { TogglePreview(); };
            ButtonOf("Legacy").Click+=delegate { Legacy(); };
            ButtonOf("Program").Click+=delegate { ShowMenu("Program"); };
            ButtonOf("Tools").Click+=delegate { ShowMenu("Tools"); };
            ButtonOf("Help").Click+=delegate { ShowMenu("Help"); };
            ButtonOf("Dismiss").Click+=delegate { toastUntil=0; link.Send("dismiss"); };
            Window.PreviewKeyDown+=delegate(object sender, KeyEventArgs e) {
                if (e.IsRepeat) return;
                bool ctrl=(Keyboard.Modifiers&ModifierKeys.Control)!=0;
                if (ctrl && e.Key==Key.P) TogglePause();
                else if (ctrl && e.Key==Key.T) ToggleTheme();
                else if (ctrl && e.Key==Key.M) ToTray();
                else if (ctrl && e.Key==Key.D) Export();
                else if (e.Key==Key.F5 && !ctrl) Refresh();
                else if (e.Key==Key.F6 && !ctrl) TogglePreview();
                else if (e.Key==Key.F1) Help();
                else return;
                e.Handled=true;
            };
        }

        void ToggleTheme() { ApplyTheme(!day); link.Send("theme",day?"light":"dark"); }
        void TogglePause() { link.Send("paused", !B("paused")); }
        void TogglePreview() { link.Send("preview",!B("preview")); }
        void EndHold() {
            if (holdToken==null) return;
            if (held) link.Send("check","end",profile,holdToken);
            held=false;holdToken=null;
            if (ButtonOf("Check").IsMouseCaptured) ButtonOf("Check").ReleaseMouseCapture();
        }
        void CheckHold() {
            if (holdToken==null) return;
            double now=uptime.Elapsed.TotalSeconds;
            var button=ButtonOf("Check");
            if (!Window.IsActive || !button.IsMouseCaptured || !button.IsVisible ||
                Mouse.LeftButton!=MouseButtonState.Pressed || !B("checkable") || now-holdAt>=5.35) {
                EndHold();return;
            }
            if(now-holdAt>=.35 && now>=heartbeat) {
                link.Send("check",held?"keep":"begin",profile,holdToken);
                held=true;heartbeat=now+.045;
            }
        }
        void ToTray() { tray.Visible=true; Window.Hide(); }
        void Restore() {
            if (closing) return;
            Window.Show(); tray.Visible=false;
            if (Window.WindowState==WindowState.Minimized) Window.WindowState=WindowState.Normal;
            Window.Activate();
        }
        void Tick(object sender, EventArgs args) {
            if (focus.WaitOne(0)) Restore();
            CheckHold();
            var data=link.Take();
            if (data!=null) {
                state=data;
                if (!Window.IsVisible || Window.WindowState==WindowState.Minimized) return;
                updating=true;
                try { RenderState(); } finally { updating=false; }
            } else if (link.Dead || link.Stale) {
                Label("LinkLabel").Text="引擎未就绪";
                Find<System.Windows.Shapes.Ellipse>("LinkDot").Fill=BrushOf("Amber");
                Label("OutputMode").Text="离线";
                ClearSignals();
            }
            DisplayNotice();
        }
    }
}
