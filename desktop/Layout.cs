using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shapes;
using System.Windows.Automation;

namespace RallyDS {
    sealed partial class Studio {
        readonly TelemetryChart chart = new TelemetryChart();
        readonly PadArt art = new PadArt();
        readonly TextBlock[] figures=new TextBlock[4], units=new TextBlock[4], meterNames=new TextBlock[4], readings=new TextBlock[4];
        readonly Meter[] meters=new Meter[4];
        readonly Dictionary<string,Button> rows=new Dictionary<string,Button>(), choices=new Dictionary<string,Button>();
        readonly Dictionary<string,TextBlock> hints=new Dictionary<string,TextBlock>(), inputs=new Dictionary<string,TextBlock>(), tunings=new Dictionary<string,TextBlock>();
        readonly Dictionary<string,Border> markers=new Dictionary<string,Border>();
        readonly Dictionary<string,Slider> sliders=new Dictionary<string,Slider>();
        readonly Dictionary<string,string> info=new Dictionary<string,string> {
            {"game","跟随正在运行的游戏。两款 WRC 同时运行时暂停反馈"},
            {"wrc7","切换至 WRC 7，共享内存遥测需要 WRC 补丁"},
            {"wrc9","切换至 WRC 9，共享内存遥测需要 WRC 补丁"},
            {"dr2","切换至 DiRT Rally 2.0，接收本机 UDP 20777 数据"}
        };
        void ApplyTheme(bool light) {
            day=light;
            string[] keys={"Canvas","Side","Title","Ink","Secondary","Muted","Accent","Amber","Track","Rule","Selected","AccentRule","Control","Hover","Plot","Grid","GridFaint","Pad","Warning","Knob","Edge","Pop"};
            string[] dark={"181B20","13161A","101317","F0F3F6","C4CCD6","95A1AF","51DAC1","F4AF68","343D47","2B333C","153932","235B52","22282F","2C363F","12161A","303943","222930","37434E","402E20","182722","343A42","20262D"};
            string[] white={"FFFFFF","F3F5F7","F8FAFB","17212A","394755","65717F","007E70","AB5707","DFE5E9","DCE2E7","DCF3EE","9DD9CD","F7F9FA","E4ECF0","F7F9FA","DBE3E7","E9EFF2","E0E8ED","FFF1DE","FFFFFF","BCC6CA","FFFFFF"};
            for(int i=0;i<keys.Length;i++) {
                var brush=new SolidColorBrush((Color)ColorConverter.ConvertFromString("#"+(day?white:dark)[i]));
                brush.Freeze();Window.Resources[keys[i]]=brush;
            }
            Label("ThemeIcon").Text=light?"\uE708":"\uE706";
            Label("ThemeName").Text=light?"夜间模式":"日间模式";
            art.InvalidateVisual();chart.InvalidateVisual();
            foreach(var m in meters) if (m!=null) m.InvalidateVisual();
        }

        TextBlock Text(string label,string tone="Ink",double size=13) {
            var b=new TextBlock { Text=label, FontSize=size, VerticalAlignment=VerticalAlignment.Center };
            b.SetResourceReference(TextBlock.ForegroundProperty,tone);
            return b;
        }
        TextBlock Glyph(string label,double size=15) {
            var t=new TextBlock { Text=label,Style=StyleOf("MDL"),FontSize=size,VerticalAlignment=VerticalAlignment.Center,
                                  TextAlignment=TextAlignment.Center };
            return t;
        }
        static ColumnDefinition Column(double width=0) {
            return new ColumnDefinition { Width=width==0?new GridLength(1,GridUnitType.Star):new GridLength(width) };
        }
        static void Place(Grid grid,UIElement child,int col=0,int row=0) {
            Grid.SetColumn(child,col);Grid.SetRow(child,row);
            grid.Children.Add(child);
        }

        void BuildTrees() {
            var devices=Find<StackPanel>("PadTree");
            var titleBlock=Text("设备状态","Secondary",13);
            titleBlock.FontWeight=FontWeights.SemiBold;
            titleBlock.Margin=new Thickness(9,7,0,9);
            devices.Children.Add(titleBlock);
            string[] ids={"usb","adaptive","voice"};
            string[] titles={"DualSense","自适应扳机","握把音圈"};
            string[] icons={"\uE7FC","\uE9D9","\uE767"};
            for(int i=0;i<ids.Length;i++){
                var row=new Grid {Height=33,Margin=new Thickness(9,0,9,0)};
                row.ColumnDefinitions.Add(Column(24));
                row.ColumnDefinitions.Add(Column());
                row.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
                var symbol=Glyph(icons[i],14);
                symbol.SetResourceReference(TextBlock.ForegroundProperty,"Muted");
                symbol.HorizontalAlignment=HorizontalAlignment.Left;
                Place(row,symbol,0);
                Place(row,Text(titles[i],"Ink",13),1);
                var hint=Text("—","Muted",11.5);
                AutomationProperties.SetAutomationId(hint,"State_"+ids[i]);
                hints[ids[i]]=hint;
                Place(row,hint,2);
                devices.Children.Add(row);
            }
            var panel="GameTree";
            var mode="game";
            var keys=games;
            var title="游戏";
            var parent=Find<StackPanel>(panel);
            var head=new Button { Height=30,Padding=new Thickness(5,0,7,0),HorizontalContentAlignment=HorizontalAlignment.Stretch };
            var hg=new Grid();
            var arrow=Glyph("\uE70D",10);arrow.HorizontalAlignment=HorizontalAlignment.Left;
            arrow.SetResourceReference(TextBlock.ForegroundProperty,"Muted");
            var label=Text(title,"Secondary",13);label.FontWeight=FontWeights.SemiBold;label.Margin=new Thickness(20,0,0,0);
            var count=Text("","Muted",11);count.HorizontalAlignment=HorizontalAlignment.Right;hints[mode+"Count"]=count;
            hg.Children.Add(arrow);hg.Children.Add(label);hg.Children.Add(count);head.Content=hg;parent.Children.Add(head);
            var children=new StackPanel { Margin=new Thickness(0,5,0,0) };
            parent.Children.Add(children);
            head.Click+=delegate {
                bool show=children.Visibility!=Visibility.Visible;
                children.Visibility=show?Visibility.Visible:Visibility.Collapsed;
                arrow.Text=show?"\uE70D":"\uE76C";
            };
            AutomationProperties.SetName(head,title);
            foreach(string key in new[]{mode}.Concat(keys)) {
                bool auto=key==mode;
                string name=auto?"自动识别":names[key];
                string icon=auto?"\uE895":"\uE7C1";
                var row=new Button { Height=39,Padding=new Thickness(0),Margin=new Thickness(0,1,0,1),ToolTip=info[key],HorizontalContentAlignment=HorizontalAlignment.Stretch };
                var grid=new Grid();
                grid.ColumnDefinitions.Add(Column(9));
                grid.ColumnDefinitions.Add(Column(29));
                grid.ColumnDefinitions.Add(Column());
                grid.ColumnDefinitions.Add(new ColumnDefinition{Width=GridLength.Auto});
                var bar=new Border { Width=3,Height=17,CornerRadius=new CornerRadius(1.5) };
                bar.SetResourceReference(Border.BackgroundProperty,"Accent");
                markers[key]=bar;
                Place(grid,bar);
                var ico=Glyph(icon,auto?15:16);
                if(!auto) {
                    ico.RenderTransform=new RotateTransform(-8,14,10);
                }
                Place(grid,ico,1);
                var nameBlock=new TextBlock { Text=name, FontSize=13.5, Margin=new Thickness(3,0,0,0),VerticalAlignment=VerticalAlignment.Center };
                Place(grid,nameBlock,2);
                var note=Text("","Muted",11);note.Margin=new Thickness(3,0,10,0);
                Place(grid,note,3);
                AutomationProperties.SetAutomationId(note,"State_"+key);
                hints[key]=note;
                row.Content=grid;
                rows[key]=row;
                row.Click+=delegate {link.Send(mode,auto?"auto":key);};
                AutomationProperties.SetName(row,name);
                children.Children.Add(row);
            }
        }

        void CreateInstruments() {
            Find<Grid>("ChartBox").Children.Add(chart);
            Find<Grid>("Illustration").Children.Add(art);
            string[] labels={"车速","发动机转速","挡位","横向加速度"};
            string[] unit={"km/h","rpm","","g"};
            for(int i=0;i<4;i++) {
                var col=new StackPanel();
                col.Children.Add(Text(labels[i],"Muted",12));
                var strip=new StackPanel { Orientation=Orientation.Horizontal, Margin=new Thickness(0,1,0,0) };
                figures[i]=new TextBlock { Text="—",Style=StyleOf("Number") };
                AutomationProperties.SetAutomationId(figures[i],new[]{"SpeedValue","RpmValue","GearValue","LatValue"}[i]);
                units[i]=Text(unit[i],"Muted",13);
                units[i].Margin=new Thickness(7,13,0,0);
                strip.Children.Add(figures[i]);strip.Children.Add(units[i]);
                col.Children.Add(strip);
                var group=new Border { Child=col,Padding=new Thickness(i==0?0:22,0,4,0), BorderThickness=new Thickness(i==0?0:1,0,0,0),Height=61,VerticalAlignment=VerticalAlignment.Top,Margin=new Thickness(0,1,0,0) };
                group.SetResourceReference(Border.BorderBrushProperty,"Rule");
                Find<System.Windows.Controls.Primitives.UniformGrid>("Numbers").Children.Add(group);
                var container=new StackPanel {Margin=new Thickness(0,0,23,0),VerticalAlignment=VerticalAlignment.Center};
                var line=new Grid();
                meterNames[i]=Text(new[]{"R2 阻力","L2 阻力","左音圈","右音圈"}[i],"Secondary",12);
                readings[i]=Text("—","Ink",13);
                AutomationProperties.SetAutomationId(readings[i],new[]{"RightTrigger","LeftTrigger","LeftGrip","RightGrip"}[i]);
                // LabeledBy 会覆盖 WPF TextBlock 的 UIA Name，数值需独立读取。
                AutomationProperties.SetAutomationId(meterNames[i],new[]{"RightTriggerLabel","LeftTriggerLabel","LeftGripLabel","RightGripLabel"}[i]);
                readings[i].FontFamily=new FontFamily("Bahnschrift, Segoe UI");
                readings[i].HorizontalAlignment=HorizontalAlignment.Right;
                line.Children.Add(meterNames[i]);line.Children.Add(readings[i]);
                container.Children.Add(line);
                meters[i]=new Meter { Tone=i==1?"Amber":"Accent",Height=8,Margin=new Thickness(0,8,0,1) };
                container.Children.Add(meters[i]);
                Find<System.Windows.Controls.Primitives.UniformGrid>("Meters").Children.Add(container);
            }
        }

        void BuildTuning() {
            var bar=Find<StackPanel>("PresetBar");
            foreach(string preset in presets) {
                var btn=new Button { Content=names[preset], Height=29,Width=57,FontSize=12,Padding=new Thickness(0),Margin=new Thickness(3,0,0,0) };
                btn.Click+=delegate { if(profile!="") link.Send("preset",preset,profile); };
                btn.ToolTip=preset=="custom"?"拖动滑杆自动保存，点击可找回上次手动调节":"套用"+names[preset]+"预设，保留上次手动调节";
                ToolTipService.SetShowOnDisabled(btn,true);
                choices[preset]=btn;bar.Children.Add(btn);
            }
            var reset=new Button {Content=Glyph("\uE777",14), ToolTip="恢复当前游戏的默认值",Height=29,Width=31,Padding=new Thickness(0),Margin=new Thickness(7,0,0,0)};
            reset.Click+=delegate { if(profile!="") link.Send("preset","normal",profile); };
            bar.Children.Add(reset);
            var grid=Find<Grid>("Controls");
            var labels=new[]{"R2 油门","L2 刹车","左侧音圈","右侧音圈","路面细节","冲击强度"};
            var tips=new[]{"油门扳机持续阻力与事件力度","刹车扳机阻力与防抱死反馈","左侧音圈震动增益",
                           "右侧音圈震动增益","路面纹理与打滑反馈增益","碰撞、落地、换挡和路肩的冲击增益"};
            for (int j=0;j<paramsList.Length;j++) {
                int i=j;
                string k=paramsList[i];
                var row=new Grid { VerticalAlignment=VerticalAlignment.Center,ToolTip=tips[i] };
                row.ColumnDefinitions.Add(Column(76));
                row.ColumnDefinitions.Add(Column());
                row.ColumnDefinitions.Add(Column(52));
                Place(row,tunings[k]=Text(labels[i],"Secondary"));
                var slider=new Slider { Style=StyleOf("SliderSmall"),Minimum=0,Maximum=i<2?100:150,Value=i<2?70:100 };
                AutomationProperties.SetName(slider,labels[i]);
                sliders[k]=slider;
                Place(row,slider,1);
                var amount=Text("—","Ink",13);
                amount.TextAlignment=TextAlignment.Right;amount.FontFamily=new FontFamily("Bahnschrift, Segoe UI");
                inputs[k]=amount;Place(row,amount,2);
                slider.ValueChanged+=delegate {
                    int value=(int)Math.Round(slider.Value);
                    amount.Text=value+"%";
                    if (!updating && profile!="") link.Send("tune",value,profile,k);
                };
                // 点击轨道后仍可继续拖动，不必精确按中滑块。
                bool drag=false;
                Action<MouseEventArgs> set=delegate(MouseEventArgs e) {
                    double f=(e.GetPosition(slider).X-8)/Math.Max(1,slider.ActualWidth-16);
                    slider.Value=Math.Round(Math.Min(1,Math.Max(0,f))*slider.Maximum);
                };
                slider.PreviewMouseLeftButtonDown+=delegate(object o,MouseButtonEventArgs e) {
                    e.Handled=true;slider.Focus();drag=slider.CaptureMouse();set(e);
                };
                slider.PreviewMouseMove+=delegate(object o,MouseEventArgs e) {
                    if (drag && e.LeftButton==MouseButtonState.Pressed) {set(e);e.Handled=true;}
                };
                slider.PreviewMouseLeftButtonUp+=delegate(object o,MouseButtonEventArgs e) {
                    if (drag) {set(e);drag=false;slider.ReleaseMouseCapture();e.Handled=true;}
                };
                slider.LostMouseCapture+=delegate {drag=false;};
                Place(grid,row,i%2*2,i/2);
            }
        }
    }
}
