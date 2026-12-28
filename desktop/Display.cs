using System;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;

namespace RallyDS {
    sealed partial class Studio {
        void Select(Button b,bool on,bool active) {
            b.Background=on?BrushOf("Selected"):Brushes.Transparent;
            b.Foreground=BrushOf(on||active?"Accent":"Secondary");
            b.FontWeight=on?FontWeights.SemiBold:FontWeights.Normal;
        }
        void DeviceStatus(string key, string label, bool on, bool demo) {
            hints[key].Text=label;
            hints[key].Foreground=BrushOf(demo?"Amber":on?"Accent":"Muted");
        }
        void Trees() {
            bool demo=B("preview"), online=S("active")!="", usb=S("detail")=="USB";
            string stateText=demo?"预览":!online?"未连接":B("paused")?"已暂停":B("older")?"已让出":"待命";
            bool driving=online&&B("sent")&&!demo;
            bool coil=driving&&B("sound");
            DeviceStatus("usb",demo?"模拟":online?S("detail"):"未连接",online,demo);
            DeviceStatus("adaptive",driving?"反馈中":stateText,driving,demo);
            DeviceStatus("voice",coil?"四声道":(online&&!demo&&!usb?"需要 USB":driving?"未启用":stateText),coil,demo);
            hints["gameCount"].Text=games.Count(k=>Contains(state,"running",k))+" 个运行中";
            foreach(var pair in rows) {
                string key=pair.Key;
                bool auto=key=="game";
                bool selected=S("game")==(auto?"auto":key);
                bool active=!auto && key==S("source");
                Select(pair.Value,selected,active);
                markers[key].Opacity=selected?1:0;
                var note=hints[key];
                if (auto) note.Text=selected?"已启用":"";
                else if(active && demo) note.Text="预览";
                else if (Contains(state,"running",key)) note.Text=active?"接收中":"运行中";
                else {
                    switch(Str(D("installed"),key)) {
                    case "ready": note.Text="已安装";break;
                    case "patch": note.Text="缺补丁";break;
                    case "missing": note.Text="未检测";break;
                    default:note.Text="";break;
                    }
                }
                note.Foreground=BrushOf(demo&&active?"Amber":active||selected&&auto?"Accent":"Muted");
            }
        }
        void ClearSignals() {
            foreach (var n in figures) n.Text="—";
            foreach (var n in readings) n.Text="—";
            foreach (var m in meters) {m.Value=0;m.InvalidateVisual();}
            Label("Gas").Text=Label("Brake").Text="—";
            Label("Rate").Text="";
            foreach(var key in new[]{"usb","adaptive","voice"})
                if(hints.ContainsKey(key)) DeviceStatus(key,"—",false,false);
            Label("ChartHint").Visibility=Visibility.Visible;
            Label("ChartHint").Text="等待反馈引擎";
            chart.Sample("",false,0,0);
        }
        string Event() {
            if (!B("live")) return "";
            switch(S("event")){
            case "crash":return "碰撞";
            case "landing":return "落地";
            case "scrape":return "擦碰";
            }
            if (S("ltTag").StartsWith("ABS")) return "ABS 介入";
            if (S("rtTag")=="SHIFT") return "换挡";
            if (S("rtTag")=="REDLINE") return "转速红线";
            if (S("rtTag")=="SLIP" || I("slip")>=55) return "车轮打滑";
            if (I("lock")>=55) return "制动抱死";
            return "";
        }
        void RenderState() {
            bool acknowledged=I("rev")>=link.Sent;
            if (acknowledged && day!=(S("theme")=="light")) ApplyTheme(!day);
            bool demo=B("preview"), paused=B("paused"), live=B("live");
            bool testing=S("check")!="";
            ButtonOf("Check").Visibility=B("checkable")?Visibility.Visible:Visibility.Collapsed;
            ButtonOf("Check").Content=testing?"松开停止":"按住试感";
            string pad=S("active");
            bool any=pad!="";
            string key=S("key");
            string game=S("selected");
            if (acknowledged && profile!=key) {
                foreach (var s in sliders.Values) if (s.IsMouseCaptured) s.ReleaseMouseCapture();
                profile=key;
            }
            Trees();
            bool running=Contains(state,"running",game);
            Label("GameName").Text=names[game]+(demo?"   ·   模拟赛段":"");
            Label("PlayText").Text=running?names[game]+" 已运行":"启动 "+names[game];
            ButtonOf("StartGame").IsEnabled=!running;
            ButtonOf("StartGame").ToolTip=running?"游戏进程已在运行":"通过 Steam 启动 "+names[game];
            bool legacy=games.Any(g=>Contains(D("legacy"),"targets",g));
            ButtonOf("Legacy").Visibility=legacy?Visibility.Visible:Visibility.Collapsed;
            string device=S("model")=="DualSense Edge"?"DualSense Edge":"Sony DualSense";
            if (any) {
                Label("DeviceName").Text=demo?"DualSense  预览":device;
                Label("DeviceSub").Text=demo?"模拟赛段   ·   手柄输出已隔离":S("detail")+
                    (S("detail")!="USB"?"   ·   通过 USB 启用握把音圈":
                     B("sound")?"   ·   四声道音圈":B("sent")?"   ·   等待四声道端点":"   ·   已连接");
            } else {
                Label("DeviceName").Text="等待 DualSense 连接";
                Label("DeviceSub").Text="请用 USB 数据线连接 PS5 手柄";
            }
            Find<Ellipse>("DeviceDot").Fill=BrushOf(demo?"Amber":any?"Accent":"Muted");
            art.Connected=any;art.Gas=I("throttle");art.Brake=I("brake");art.InvalidateVisual();
            Label("OutputMode").Text=testing?S("check")+"试感":paused?"反馈已暂停":demo?"离线预览":B("older")?"等待旧版退出":
                B("sent")?"反馈中":!any?"未连接":live?"正在同步":"待命";
            Label("OutputMode").Foreground=BrushOf(paused||demo||testing?"Amber":B("sent")?"Accent":"Muted");
            Label("PauseText").Text=paused?"恢复反馈":"暂停反馈";
            Label("PauseIcon").Text=paused?"\uE768":"\uE769";
            Label("PreviewText").Text=demo?"退出预览":"离线预览";
            Label("PreviewIcon").Text=demo?"\uE71A":"\uE768";
            ButtonOf("Preview").Foreground=BrushOf(demo?"Amber":"Secondary");
            Label("Rate").Text=live?I("hz")+" Hz    ·    帧龄 "+I("age")+" ms":
                    S("source")!=""?"等待遥测":"等待游戏";
            Label("EventName").Text=Event();
            Label("Gas").Text=any||live?I("throttle")+"%":"—";
            Label("Brake").Text=any||live?I("brake")+"%":"—";
            Label("ChartHint").Text=any?"扣动扳机查看输入":"连接手柄或进入赛段后显示曲线";
            Label("ChartHint").Visibility=live||any&&(I("throttle")+I("brake")>0)?Visibility.Collapsed:Visibility.Visible;
            Label("ChartTime").Text=!live&&any?"手柄输入   ·   最近 6 秒":"最近 6 秒";
            chart.Sample(game+"."+pad+demo+live,live||any,I("throttle"),I("brake"));
            figures[0].Text=live?I("speed").ToString():"—";
            figures[1].Text=live?I("rpm").ToString("N0",CultureInfo.InvariantCulture):"—";
            figures[2].Text=live?S("gear"):"—";
            figures[3].Text=live?Convert.ToDouble(Get(state,"lat")).ToString("0.00",CultureInfo.InvariantCulture):"—";
            figures[1].Foreground=BrushOf(I("revs")>93?"Amber":"Ink");
            int[] values={I("r2"),I("l2"),I("left"),I("right")};
            bool pulse=S("rtTag")=="SHIFT"||S("rtTag")=="REDLINE";
            meterNames[0].Text=pulse?"R2 脉冲":"R2 阻力";
            meterNames[1].Text=S("ltTag").StartsWith("ABS")?"L2 ABS":"L2 阻力";
            for (int i=0;i<4;i++) {
                System.Windows.Automation.AutomationProperties.SetHelpText(readings[i],meterNames[i].Text);
                bool enabled=(live||testing) && any && !paused && (demo || B("sent")) && !(i>1&&!B("sound")&&!demo);
                int cap=i>1?100:i==0&&pulse?255:i==0?8:80;
                readings[i].Text=enabled?(values[i]+(i>1?"%":" / "+cap)):"—";
                meters[i].Value=enabled?Math.Min(100,(int)Math.Round(values[i]*100.0/cap)):0;
                meters[i].InvalidateVisual();
                meters[i].ToolTip=i>1?"音圈信号有效值（RMS）":"当前扳机效果的力度字节";
            }
            Label("ProfileTitle").Text="DualSense   ·   "+names[game];
            choices["custom"].IsEnabled=B("custom");
            foreach(var pair in choices) Select(pair.Value,S("preset")==pair.Key,false);
            if (acknowledged) foreach(var pair in sliders) {
                int v=Num(D("profile"),pair.Key);
                if (!pair.Value.IsMouseCaptured) {
                    pair.Value.Value=v;
                    inputs[pair.Key].Text=v+"%";
                }
            }
            Find<Ellipse>("LinkDot").Fill=BrushOf(demo||paused||S("error")!=""?"Amber":"Accent");
            Label("LinkLabel").Text=demo?"离线预览 · 输出隔离":paused?"反馈已暂停":"反馈引擎就绪";
            string status;
            if (testing) status="扣住 R2 和 L2 体验换挡与 ABS，握把依次震动。松手停止，最长 5 秒";
            else if (live) status="已读 "+I("frames").ToString("N0",CultureInfo.InvariantCulture)+" 帧     ·     轮速"+S("wheels")+"     ·     纵向 "+Convert.ToDouble(Get(state,"lon")).ToString("0.00",CultureInfo.InvariantCulture)+" g";
            else if (S("source")!="") status=game=="dr2"?"等待本机 UDP 20777 数据，进入赛段后会开始接收":"等待 WRC 共享内存，进入赛段后会开始接收";
            else if (legacy) status="发现旧版启动脚本，可从「工具」迁移";
            else status=S("game")=="auto"?"自动识别游戏已开启，保持程序运行即可":"已锁定 "+names[game]+"，保持程序运行即可";
            Label("Status").Text=status;
        }
    }
}
