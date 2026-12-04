"""Mini-lecteur Apple Music du visuel (en haut à gauche).

Apple Music pour Windows ne laisse pas intégrer sa fenêtre : le visuel lit le morceau en cours et pilote la
lecture par les contrôles média de Windows (SMTC), comme le menu Volume de Windows. L'accès à SMTC se fait par
musique.ps1 (PowerShell + C# compilé à la volée), pour rester sans dépendance Python.
"""
import base64
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

ICI = Path(__file__).resolve().parent
COMMANDES = {"lecture", "suivant", "precedent"}


class Musique:
    """Tient l'état du morceau en cours (`dernier`) et la pochette, diffuse `{"genre": "musique"}` à la page
    quand le morceau, la lecture ou la position (saut de plus de 2 s) changent."""

    def __init__(self, diffuser):
        self.diffuser = diffuser
        self.dernier = None
        self.pochette = None  # octets JPEG/PNG du morceau en cours
        self.version = 0
        self.proc = None
        self.fini = False
        self.verrou = threading.Lock()
        if os.name == "nt":
            threading.Thread(target=self._boucle, daemon=True).start()

    def arreter(self):
        self.fini = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def commande(self, action):
        if action not in COMMANDES:
            raise ValueError("Commande inconnue.")
        p = self.proc
        if not p or p.poll() is not None:
            raise ValueError("Apple Music n'est pas joignable.")
        with self.verrou:
            p.stdin.write((action + "\n").encode("utf-8"))
            p.stdin.flush()

    def _boucle(self):
        exe = shutil.which("powershell") or "powershell"
        args = [exe, "-NoProfile", "-NonInteractive", "-MTA", "-ExecutionPolicy", "Bypass",
                "-File", str(ICI / "musique.ps1")]
        while not self.fini:
            try:
                self.proc = subprocess.Popen(args, cwd=str(ICI), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, creationflags=0x08000000)
                for ligne in self.proc.stdout:
                    if self.fini:
                        break
                    try:
                        self._recevoir(json.loads(ligne.decode("utf-8")))
                    except ValueError:
                        continue
            except OSError:
                pass
            self._publier(None)
            if not self.fini:
                time.sleep(10)  # PowerShell tombé : on réessaie

    def _recevoir(self, d):
        if not d.get("actif"):
            return self._publier(None)
        if "pochette" in d:
            try:
                self.pochette = base64.b64decode(d["pochette"]) if d["pochette"] else None
            except ValueError:
                self.pochette = None
            self.version += 1
        etat = {"titre": d.get("titre") or "", "artiste": d.get("artiste") or "", "album": d.get("album") or "",
                "lecture": d.get("statut") == "playing", "position": float(d.get("position") or 0),
                "duree": float(d.get("duree") or 0), "suivant": bool(d.get("suivant")),
                "precedent": bool(d.get("precedent")),
                "pochette": f"/musique/pochette?v={self.version}" if self.pochette else None,
                "le": time.time()}
        self._publier(etat)

    def _publier(self, etat):
        avant = self.dernier
        if etat and avant:
            memes = all(etat[k] == avant[k] for k in etat if k not in ("position", "le"))
            attendu = avant["position"] + (etat["le"] - avant["le"] if avant["lecture"] else 0)
            if memes and abs(etat["position"] - attendu) < 2:
                return
        elif etat is None and avant is None:
            return
        self.dernier = etat
        self.diffuser({"genre": "musique", "musique": etat})

    def image(self):
        """(type, octets) de la pochette, ou None."""
        o = self.pochette
        if not o:
            return None
        return ("image/png" if o[:4] == b"\x89PNG" else "image/jpeg"), o
