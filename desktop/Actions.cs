using System;
using System.Diagnostics;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;

namespace RallyDS {
    sealed partial class Studio {
        Popup popup;
        void ShowMenu(string anchor) {
            if (popup!=null) popup.IsOpen=false;
            var holder=new StackPanel { Width=240, Margin=new Thickness(5) };
            popup=new Popup { PlacementTarget=ButtonOf(anchor), Placement=PlacementMode.Bottom,StaysOpen=false,
                AllowsTransparency=true, VerticalOffset=3,Child=new Border { Child=holder, CornerRadius=new CornerRadius(6),
                Background=BrushOf("Pop"),BorderBrush=BrushOf("Edge"),BorderThickness=new Thickness(1) } };
            Action<string,string,Action> add=delegate(string label,string shortcut,Action handler) {
                var row=new Grid();
                var txt=new TextBlock { Text=label,Foreground=BrushOf("Ink"),VerticalAlignment=VerticalAlignment.Center };
                var key=new TextBlock { Text=shortcut,FontSize=12,Foreground=BrushOf("Muted"),VerticalAlignment=VerticalAlignment.Center,HorizontalAlignment=HorizontalAlignment.Right };
                row.Children.Add(txt);row.Children.Add(key);
                var b=new Button { Style=StyleOf("Btn"),HorizontalContentAlignment=HorizontalAlignment.Stretch,
                    Content=row,Height=35,Padding=new Thickness(11,0,11,0),FontFamily=Window.FontFamily,FontSize=13 };
                b.Click+=delegate { popup.IsOpen=false;handler(); };
                b.PreviewKeyDown+=delegate(object sender,KeyEventArgs e) {
                    if(e.Key==Key.Escape){popup.IsOpen=false;ButtonOf(anchor).Focus();}
                    if(e.Key==Key.Down||e.Key==Key.Up){
                        b.MoveFocus(new TraversalRequest(e.Key==Key.Down?FocusNavigationDirection.Next:FocusNavigationDirection.Previous));e.Handled=true;
                    }
                };
                holder.Children.Add(b);
            };
            if (anchor=="Program") {
                add("保存最近 5 秒反馈","Ctrl+D",Export);
                add("最小化到托盘","Ctrl+M",ToTray);
                add("退出并释放手柄","Alt+F4",delegate{Window.Close();});
            } else if (anchor=="Tools") {
                add("重新检测设备与游戏","F5",Refresh);
                add(B("preview")?"退出离线预览":"离线预览","F6",TogglePreview);
                add(B("paused")?"恢复反馈":"暂停反馈","Ctrl+P",TogglePause);
                add("重新标定 DR2 轮速","",delegate {
                    if (S("source")=="dr2" && B("live")) { link.Send("recalibrate"); Say("正在重新标定轮速与悬挂"); }
                    else Say("请先进入 DiRT Rally 2.0 赛段");
                });
                add("管理旧版 Steam 启动项","",Legacy);
            } else {
                add("使用说明与快捷键","F1",Help);
                add("关于 RallyDS","",delegate { Dialog("RallyDS  1.0.0","原生 Windows 桌面版\n\n适用于 PS5 DualSense 手柄，适配 WRC 7、WRC 9 和 DiRT Rally 2.0。\n\n设置保存在程序目录的 settings.json。反馈引擎通过本地管道连接，不启动网页服务。\n\n第三方组件和授权详见程序目录中的 NOTICE.md。",""); });
            }
            popup.IsOpen=true;
            holder.Children[0].Focus();
        }
        bool Dialog(string title,string message,string action) {
            var win=new Window { Owner=Window,WindowStyle=WindowStyle.None,ResizeMode=ResizeMode.NoResize,
                SizeToContent=SizeToContent.Height, Width=480, Background=BrushOf("Pop"),Foreground=BrushOf("Ink"),
                ShowInTaskbar=false,FontFamily=Window.FontFamily,FontSize=13,WindowStartupLocation=WindowStartupLocation.CenterOwner,Title=title };
            var panel=new StackPanel{Margin=new Thickness(25,22,25,20)};
            win.Content=new Border{Child=panel,BorderThickness=new Thickness(1),BorderBrush=BrushOf("Edge")};
            var heading=new TextBlock{Text=title,FontSize=18,FontWeight=FontWeights.SemiBold};
            panel.Children.Add(heading);
            panel.Children.Add(new TextBlock { Text=message,Foreground=BrushOf("Secondary"),TextWrapping=TextWrapping.Wrap,
                Margin=new Thickness(0,15,0,21),LineHeight=23 });
            var actions=new StackPanel{Orientation=Orientation.Horizontal,HorizontalAlignment=HorizontalAlignment.Right};
            panel.Children.Add(actions);
            if (action!="") {
                var cancel=new Button{Content="取消",Style=StyleOf("Btn"),Foreground=BrushOf("Secondary"),Margin=new Thickness(0,0,6,0),IsCancel=true};
                cancel.Click+=delegate{win.DialogResult=false;};actions.Children.Add(cancel);
            }
            var confirm=new Button { Content=action==""?"知道了":action,Style=StyleOf("Outline"),Background=BrushOf("Selected"),
                Foreground=BrushOf("Accent"),BorderBrush=BrushOf("AccentRule"),MinWidth=86,IsDefault=action=="" };
            confirm.Click+=delegate{win.DialogResult=true;};actions.Children.Add(confirm);
            win.PreviewKeyDown+=delegate(object o,KeyEventArgs e){if(e.Key==Key.Escape)win.DialogResult=false;};
            foreach(var item in Window.Resources.Keys) win.Resources[item]=Window.Resources[item];
            return win.ShowDialog()==true;
        }
        void Help() {
            Dialog("使用 RallyDS",
                "用 USB 数据线连接 DualSense。左侧可以锁定游戏，也可选择“自动识别”跟随游戏进程。\n\n"+
                "保持 RallyDS 打开，再从左下角或 Steam 启动游戏。WRC 需要遥测补丁，DR2 使用本机 UDP 20777。握把震动需要 USB 四声道音频端点。\n\n"+
                "调节即时生效，每款游戏单独保存。选择“标准”恢复默认。离线预览只显示模拟信号。\n\n"+
                "F5  重新检测               F6  离线预览\nCtrl+P  暂停反馈         Ctrl+T  明暗切换\nCtrl+M  收入托盘         Ctrl+D  保存诊断","");
        }
        void Refresh() {
            link.Send("refresh");link.Send("scan");
            Say("正在重新检测手柄、游戏和旧启动项",2);
        }
        void Export() {
            if(!B("live")) {Say("暂无遥测数据，请先进入赛段或开启离线预览");return;}
            link.Send("export");
        }
        void Legacy() {
            if (B("working")) {Say("正在检查启动项");return;}
            var legacy=D("legacy");
            string list=String.Join("、",games.Where(k=>Contains(legacy,"targets",k)).Select(k=>names[k]));
            bool restore=list=="";
            if (restore && !Flag(legacy,"restore")) {
                link.Send("scan");
                Dialog("旧版 Steam 启动项","当前没有发现匹配的旧版启动项。新版可直接使用，无需再填写 Steam 参数。\n\n只识别此前配置的三个 RallyDS 批处理路径。自定义参数和其他游戏会保留。","");
                return;
            }
            string title=restore?"恢复旧版启动项":"迁移旧版启动项";
            string text=restore?"恢复之前移除的 RallyDS 启动脚本。Steam 再次启动游戏时将运行原来的批处理。":
                list+" 使用旧版批处理，可能弹出黑色窗口或启动第二个反馈进程。\n\n迁移会备份并清空这些旧启动项。以后先打开 RallyDS，再从界面或 Steam 启动游戏，无需输入任何参数。";
            if (Dialog(title,text+"\n\n请先从 Steam 菜单完全退出，再点击下方按钮。不会更改游戏、补丁或其他自定义选项。",restore?"恢复旧版":"迁移启动项"))
                link.Send(restore?"restore":"migrate");
        }
        void Launch() {
            string game=S("selected");
            if (!appIds.ContainsKey(game)||Contains(state,"running",game)) return;
            if (Contains(D("legacy"),"targets",game)) { Legacy(); return; }
            if (launched>0 && uptime.Elapsed.TotalSeconds-launched<5) return;
            if (B("preview")) link.Send("preview",false);
            if (Str(D("installed"),game)=="missing" &&
                !Dialog("未在本机检测到 "+names[game],"可交给 Steam 检查安装状态。游戏尚未安装时，Steam 可能会显示安装提示。","在 Steam 打开")) return;
            try {
                Process.Start(new ProcessStartInfo("steam://rungameid/"+appIds[game]) { UseShellExecute=true });
                launched=uptime.Elapsed.TotalSeconds;
                Say("已向 Steam 请求启动 "+names[game]);
            } catch (System.ComponentModel.Win32Exception) {
                Say("无法打开 Steam，请确认客户端已安装");
            }
        }
    }
}
