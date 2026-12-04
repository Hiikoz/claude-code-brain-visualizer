# Mini-lecteur Apple Music du visuel (lancé par musique.py, en MTA : en STA les appels WinRT ne finissent jamais).
# Lit le morceau en cours par les contrôles média de Windows (SMTC) et écrit une ligne JSON par seconde sur stdout.
# Lit sur stdin les commandes : lecture, suivant, precedent. S'arrête quand stdin se ferme (serveur arrêté).
$wm = Join-Path $env:SystemRoot 'System32\WinMetadata'
$fw = [System.Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()
$refs = @("$wm\Windows.Foundation.winmd", "$wm\Windows.Media.winmd", "$wm\Windows.Storage.winmd",
  "${fw}System.Runtime.dll", "${fw}System.IO.dll", "${fw}mscorlib.dll", "${fw}System.dll")
$src = @'
using System;
using System.Collections.Concurrent;
using System.Globalization;
using System.Text;
using System.Threading;
using Windows.Foundation;
using Windows.Media.Control;
using Windows.Storage.Streams;

public static class Lecteur {
  static GlobalSystemMediaTransportControlsSessionManager mgr;
  static readonly ConcurrentQueue<string> commandes = new ConcurrentQueue<string>();
  static readonly AutoResetEvent reveil = new AutoResetEvent(false);
  static string cle = null, pochette = null;
  static DateTime changement = DateTime.MinValue;

  // Pas de AsTask : System.Runtime.WindowsRuntime demande Windows.winmd (SDK), absent du PC.
  static T A<T>(IAsyncOperation<T> op) {
    var fin = DateTime.Now.AddSeconds(5);
    while (op.Status == AsyncStatus.Started) {
      if (DateTime.Now > fin) { op.Cancel(); throw new TimeoutException(); }
      Thread.Sleep(5);
    }
    return op.GetResults();
  }

  static string J(string s) {
    if (s == null) return "null";
    var b = new StringBuilder("\"");
    foreach (char c in s) {
      if (c == '"' || c == '\\') b.Append('\\').Append(c);
      else if (c < 0x20) b.AppendFormat("\\u{0:x4}", (int)c);
      else b.Append(c);
    }
    return b.Append('"').ToString();
  }

  static string N(double x) { return Math.Round(x, 1).ToString(CultureInfo.InvariantCulture); }

  static GlobalSystemMediaTransportControlsSession Trouver() {
    if (mgr == null) mgr = A(GlobalSystemMediaTransportControlsSessionManager.RequestAsync());
    foreach (var s in mgr.GetSessions())
      if (s.SourceAppUserModelId.IndexOf("AppleMusic", StringComparison.OrdinalIgnoreCase) >= 0) return s;
    return null;
  }

  static string LirePochette(GlobalSystemMediaTransportControlsSessionMediaProperties p) {
    if (p.Thumbnail == null) return null;
    using (var st = A(p.Thumbnail.OpenReadAsync())) {
      if (st.Size == 0 || st.Size > 4000000) return null;
      var rd = new DataReader(st);
      uint n = A(rd.LoadAsync((uint)st.Size));
      var octets = new byte[n];
      rd.ReadBytes(octets);
      return Convert.ToBase64String(octets);
    }
  }

  static void Executer(GlobalSystemMediaTransportControlsSession s, string c) {
    if (c == "lecture") A(s.TryTogglePlayPauseAsync());
    else if (c == "suivant") A(s.TrySkipNextAsync());
    else if (c == "precedent") A(s.TrySkipPreviousAsync());
  }

  static string Etat() {
    var s = Trouver();
    string c;
    bool fait = false;
    while (commandes.TryDequeue(out c)) {
      if (s != null) { try { Executer(s, c); fait = true; } catch (Exception) { } }
    }
    if (s == null) { cle = null; pochette = null; return "{\"actif\":false}"; }
    if (fait) Thread.Sleep(150);
    var p = A(s.TryGetMediaPropertiesAsync());
    var info = s.GetPlaybackInfo();
    var tl = s.GetTimelineProperties();
    var statut = info.PlaybackStatus.ToString().ToLowerInvariant();
    double duree = (tl.EndTime - tl.StartTime).TotalSeconds, pos = tl.Position.TotalSeconds;
    if (statut == "playing") pos += (DateTimeOffset.Now - tl.LastUpdatedTime).TotalSeconds;
    pos = Math.Max(0, duree > 0 ? Math.Min(pos, duree) : pos);
    var b = new StringBuilder("{\"actif\":true");
    b.Append(",\"titre\":").Append(J(p.Title)).Append(",\"artiste\":").Append(J(p.Artist))
     .Append(",\"album\":").Append(J(p.AlbumTitle)).Append(",\"statut\":").Append(J(statut))
     .Append(",\"position\":").Append(N(pos)).Append(",\"duree\":").Append(N(duree))
     .Append(",\"suivant\":").Append(info.Controls.IsNextEnabled ? "true" : "false")
     .Append(",\"precedent\":").Append(info.Controls.IsPreviousEnabled ? "true" : "false");
    // La pochette arrive parfois après le titre : relue pendant 5 s après chaque changement de morceau.
    var nouvelle = p.Title + "\u0001" + p.Artist + "\u0001" + p.AlbumTitle;
    if (nouvelle != cle) { cle = nouvelle; changement = DateTime.Now; }
    if ((DateTime.Now - changement).TotalSeconds < 5) {
      string img = null;
      try { img = LirePochette(p); } catch (Exception) { }
      if (img != pochette) {
        pochette = img;
        b.Append(",\"pochette\":").Append(img == null ? "\"\"" : J(img));
      }
    }
    return b.Append("}").ToString();
  }

  public static void Boucle() {
    var sortie = new System.IO.StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false));
    var lecture = new Thread(() => {
      string ligne;
      while ((ligne = Console.In.ReadLine()) != null) { commandes.Enqueue(ligne.Trim()); reveil.Set(); }
      Environment.Exit(0);
    });
    lecture.IsBackground = true;
    lecture.Start();
    while (true) {
      string ligne;
      try { ligne = Etat(); } catch (Exception) { mgr = null; ligne = "{\"actif\":false}"; }
      sortie.WriteLine(ligne);
      sortie.Flush();
      reveil.WaitOne(1000);
    }
  }
}
'@
$cp = New-Object System.CodeDom.Compiler.CompilerParameters
foreach ($x in $refs) { [void]$cp.ReferencedAssemblies.Add($x) }
$cp.GenerateInMemory = $true
$cp.CompilerOptions = '/nostdlib'
$r = (New-Object Microsoft.CSharp.CSharpCodeProvider).CompileAssemblyFromSource($cp, $src)
if ($r.Errors.HasErrors) { foreach ($e in $r.Errors) { [Console]::Error.WriteLine($e.ToString()) }; exit 1 }
$r.CompiledAssembly.GetType('Lecteur').GetMethod('Boucle').Invoke($null, @())
