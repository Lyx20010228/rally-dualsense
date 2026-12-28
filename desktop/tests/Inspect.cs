using System;
using System.IO;
using System.Windows;
using System.Windows.Threading;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Controls;
using System.Threading;
using System.Globalization;
namespace RallyDS {
    sealed partial class Studio {
        DispatcherTimer qa;
        int step=0, stalled=0;
        string mode;
        void SetupInspection() {
            mode=Environment.GetEnvironmentVariable("RALLYQA_MODE")??"default";
            Window.ShowActivated=false;Window.ShowInTaskbar=false;
            Window.WindowStartupLocation=WindowStartupLocation.Manual;
            Window.Left=-5000;Window.Top=20;
            qa=new DispatcherTimer{Interval=TimeSpan.FromMilliseconds(120)};
            qa.Tick+=Inspect;
            qa.Start();
            File.WriteAllText("qa.log","open\n");
        }
        void Screenshot(string n,double scale=1) {
            Window.UpdateLayout();
            var grid=(FrameworkElement)Window.Content;
            var b=new RenderTargetBitmap((int)Math.Ceiling(grid.ActualWidth*scale),(int)Math.Ceiling(grid.ActualHeight*scale),96*scale,96*scale,PixelFormats.Pbgra32);
            b.Render(grid);
            var e=new PngBitmapEncoder();
            e.Frames.Add(BitmapFrame.Create(b));
            using(var f=File.Create(n+".png")) e.Save(f);
            File.AppendAllText("qa.log",n+" "+grid.ActualWidth+"x"+grid.ActualHeight+" "+Label("DeviceName").Text+" "+Label("Status").Text+" "+Label("Rate").Text+"\n");
        }
        void Click(Button b) { b.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); }
        void Inspect(object sender,EventArgs e) {
            try {
                if (link.Dead||link.Stale) throw new Exception("engine not running");
                if (profile=="" || I("rev")<link.Sent) {if(++stalled>75)throw new Exception("No reply");return;}
                if(mode=="fast" && step==0) step=3;
                if(step==0) {
                    Screenshot("idle");
                    var original=state;
                    state=new System.Collections.Generic.Dictionary<string,object>(state);
                    state["model"]="DualSense";
                    state["checkable"]=true;state["active"]="dualsense";state["detail"]="USB";
                    state["legacy"]=new System.Collections.Generic.Dictionary<string,object>{{"targets",new string[]{"wrc7"}}};
                    state["installed"]=new System.Collections.Generic.Dictionary<string,object>{{"wrc7","ready"},{"wrc9","ready"}};
                    updating=true;
                    try {
                        RenderState();Screenshot("layout-simulated");
                        if(ButtonOf("Check").Visibility!=Visibility.Visible)throw new Exception("hidden test button");
                        if(hints["usb"].Text!="USB" || Label("DeviceName").Text!="Sony DualSense")throw new Exception("USB detection");
                        state["detail"]="BT";
                        RenderState();
                        if(hints["voice"].Text!="需要 USB")throw new Exception("Bluetooth voice status");
                        state=original;RenderState();
                        File.AppendAllText("qa.log","USB and Bluetooth status PASS\n");
                    } finally {updating=false;}
                    Click(ButtonOf("Preview"));
                }
                if(step==3 && mode=="fast") {Click(ButtonOf("Preview"));}
                if(step==5) {if(!B("preview")||!B("live"))throw new Exception("preview failed");}
                if(step==53 || step==68 || step==71){
                    for(int k=0;k<4;k++){
                        var peer=System.Windows.Automation.Peers.UIElementAutomationPeer.CreatePeerForElement(readings[k]);
                        if(peer==null || peer.GetName()!=readings[k].Text || peer.GetHelpText()!=meterNames[k].Text ||
                            String.IsNullOrEmpty(peer.GetAutomationId()))throw new Exception("feedback accessibility mismatch");
                        if(step==53 && readings[k].Text=="—")throw new Exception("no output");
                        if(step==71 && readings[k].Text!="—")throw new Exception("stale output");
                    }
                    File.AppendAllText("qa.log","Feedback UIA readout "+step+" PASS\n");
                }
                if(step==53) {Screenshot("night");Click(ButtonOf("Theme"));}
                if(step==54) Export();
                if(step==56) {Screenshot("day");Click(ButtonOf("Dismiss"));Click(rows["dr2"]);}
                if(step==60) {
                    if (profile!="dr2.dualsense"||!day)throw new Exception("switch failed");
                    Click(choices["sport"]);
                }
                if(step==62){ if(sliders["rt"].Value!=85)throw new Exception("preset failed");sliders["right"].Value=137;sliders["lt"].Value=49;}
                if(step==68){
                    if(Num(D("profile"),"right")!=137 || Num(D("profile"),"lt")!=49)throw new Exception("custom failed");
                    Screenshot("ds");Click(ButtonOf("Pause"));
                }
                if(step==71){
                    if (!B("paused") || I("r2")+I("l2")+I("left")+I("right")!=0)throw new Exception("pause failed");
                    Screenshot("paused");Click(ButtonOf("Pause"));
                     Click(rows["wrc9"]);
                    Window.Width=930;Window.Height=616;
                }
                if(step==77) {
                    if(profile!="wrc9.dualsense"||sliders["lt"].Value!=70)throw new Exception("profile isolation failed");
                    Screenshot("small");Click(rows["game"]);Click(ButtonOf("Theme"));Click(ButtonOf("Preview"));
                }
                if(step==81) {
                    if(B("preview")||B("paused")||S("game")!="auto")throw new Exception("restore failed");
                    Window.Width=1280;Window.Height=810;
                    Click(ButtonOf("Tools"));
                }
                if(step==84) { if(popup!=null)popup.IsOpen=false;Screenshot("wide");ToTray(); }
                if(step==86) { Restore(); }
                if(step==88) {
                    Click(rows["dr2"]);
                }
                if(step==90) { Click(choices["normal"]); }
                if(step==92) {
                    if(!choices["custom"].IsEnabled||sliders["lt"].Value!=70)throw new Exception("custom lost");
                    Click(choices["custom"]);
                }
                if(step==94) {
                    if(sliders["lt"].Value!=49 || sliders["right"].Value!=137)throw new Exception("custom not restored");
                    Window.Width=1100; Window.Height=754;
                    Click(rows["wrc7"]);Click(ButtonOf("Preview"));
                }
                if(step==96){Click(rows["game"]);}
                if(step==160) {Screenshot("dark-full",1.5);Click(ButtonOf("Theme"));}
                if(step==162) {Screenshot("light-full",1.5);}
                if(step==165) {
                    if (Directory.GetFiles(".","feedback-*.json").Length==0) throw new Exception("diagnostics not saved");
                    File.AppendAllText("qa.log","PASS\n"); qa.Stop();Window.Close();
                }
                step++;
            } catch(Exception ex){File.AppendAllText("qa.log","FAIL "+ex.ToString());qa.Stop();Window.Close();}
        }
    }
}
