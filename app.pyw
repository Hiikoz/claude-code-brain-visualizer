"""Visuel-Cerveau en app Windows : fenêtre à part, sans barre de navigateur.

    pythonw app.pyw             lance le serveur s'il ne tourne pas, puis ouvre la fenêtre
    python app.pyw raccourci    crée les raccourcis Bureau et menu Démarrer
"""
import os
import subprocess
import sys
from pathlib import Path

ICI = Path(__file__).resolve().parent
ADRESSE = "http://127.0.0.1:4777"
NAVIGATEURS = [
    Path(os.environ.get("ProgramFiles(x86)", "")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("ProgramFiles", "")) / "Microsoft/Edge/Application/msedge.exe",
    Path(os.environ.get("ProgramFiles", "")) / "Google/Chrome/Application/chrome.exe",
    Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
]


def pythonw():
    exe = Path(sys.executable)
    sans_console = exe.with_name("pythonw.exe")
    return sans_console if sans_console.exists() else exe


def ouvrir():
    # « demarrer » lance le serveur détaché s'il ne tourne pas et attend qu'il réponde.
    subprocess.run([str(pythonw()), str(ICI / "serveur.py"), "demarrer"], cwd=str(ICI),
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   creationflags=0x08000000)
    for nav in NAVIGATEURS:
        if nav.exists():
            subprocess.Popen([str(nav), f"--app={ADRESSE}", "--start-maximized"])
            return
    os.startfile(ADRESSE)


def raccourci():
    nav = next((n for n in NAVIGATEURS if n.exists()), None)
    ico = ICI / "icone.ico"
    icone = f"{ico},0" if ico.exists() else f"{nav},0" if nav else ""
    for dossier in ("Desktop", "Programs"):  # Bureau (même redirigé par OneDrive) et menu Démarrer
        script = (
            f"$l = Join-Path ([Environment]::GetFolderPath('{dossier}')) 'Visuel-Cerveau.lnk';"
            "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($l);"
            "$s.TargetPath = $env:CIBLE; $s.Arguments = $env:ARGS; $s.WorkingDirectory = $env:DOSSIER;"
            "if ($env:ICONE) { $s.IconLocation = $env:ICONE }; $s.Description = 'Visuel-Cerveau'; $s.Save();"
            "Write-Output \"Raccourci créé : $l\""
        )
        env = dict(os.environ, CIBLE=str(pythonw()), ARGS=f'"{ICI / "app.pyw"}"',
                   DOSSIER=str(ICI), ICONE=icone)
        subprocess.run(["powershell", "-NoProfile", "-Command", script], env=env, check=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["raccourci"]:
        raccourci()
    else:
        ouvrir()
