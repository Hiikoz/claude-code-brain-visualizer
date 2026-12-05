r"""Jarvis : Claude Code parle à voix haute (voix neurale Microsoft Edge, gratuite, via edge-tts).

  python jarvis.py dis "texte"   dit un texte (test)
  python jarvis.py hook          appelé par le hook Stop (JSON sur l'entrée)
  python jarvis.py installer     ajoute les hooks dans %USERPROFILE%\.claude\settings.json
  python jarvis.py desinstaller  les retire

Fin de tour : dit la ligne « Voix : … » du message final (sinon tout le message), seulement si le
micro du visuel est allumé (config.json « micro », réglé par Visuel-Cerveau).
Pendant la lecture, etat/parle.flag existe (le visuel coupe alors son micro).
Le hook n'écrit jamais sur la sortie (Claude Code l'ajouterait au contexte) et rend la main
tout de suite : la synthèse et la lecture se font dans un processus détaché.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ICI = Path(__file__).resolve().parent
ETAT = ICI / "etat"
WINDOWS = os.name == "nt"


# --- Réglages --------------------------------------------------------------------

def reglages():
    """config.json (hors Git, écrit par le visuel) ; créé depuis config.exemple.json s'il manque."""
    f = ICI / "config.json"
    if not f.exists():
        f.write_bytes((ICI / "config.exemple.json").read_bytes())
    return json.loads(f.read_text(encoding="utf-8"))


def journal(message):
    ETAT.mkdir(exist_ok=True)
    with open(ETAT / "erreurs.log", "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + message + "\n")


# --- Texte : du Markdown à une phrase lisible -----------------------------------

def nettoyer(texte):
    t = re.sub(r"```.*?```", " ", texte, flags=re.S)                # blocs de code
    t = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", t)                  # liens
    t = re.sub(r"`([^`]*)`", lambda m: nom_court(m.group(1)), t)     # code en ligne
    t = re.sub(r"\S*[\\/]\S+", lambda m: nom_court(m.group(0)), t)   # chemins hors code
    t = re.sub(r"^\s{0,3}(#+|[-*+]|\d+\.)\s+", "", t, flags=re.M)   # titres, listes
    t = re.sub(r"^\|.*\|\s*$", " ", t, flags=re.M)                   # tableaux
    t = re.sub(r"[*_~>|]", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


def nom_court(chemin):
    """`outils/cerveau.py:12` -> cerveau.py (un chemin lu en entier est inaudible)."""
    c = re.sub(r":\d+(-\d+)?$", "", chemin.strip())
    if "/" in c or "\\" in c:
        c = re.split(r"[\\/]", c.rstrip("\\/"))[-1]
    return c


def ligne_voix(texte):
    """Dernière ligne « Voix : … » du message (le résumé à dire), sinon tout le message."""
    lignes = re.findall(r"^\s*\**Voix\s*:\**\s*(.+)$", texte, flags=re.M)
    return lignes[-1] if lignes else texte


def couper(texte, maximum):
    """Coupe à la dernière fin de phrase avant `maximum` caractères."""
    if len(texte) <= maximum:
        return texte
    debut = texte[:maximum]
    fin = max(debut.rfind(". "), debut.rfind("! "), debut.rfind("? "))
    return debut[: fin + 1] if fin > maximum // 3 else debut.rsplit(" ", 1)[0] + "."


# --- Synthèse et lecture ---------------------------------------------------------

def synthetiser(texte, r):
    """Texte -> fichier MP3 (service des voix neurales d'Edge, internet requis)."""
    import asyncio
    import edge_tts
    fd, chemin = tempfile.mkstemp(prefix="jarvis_", suffix=".mp3")
    os.close(fd)
    voix = edge_tts.Communicate(texte, r["voix"], rate=r["vitesse"], pitch=r["hauteur"])
    asyncio.run(voix.save(chemin))
    return chemin


def jouer(chemin, volume=100):
    """Lecture MP3 par Windows (MCI). Une seule voix à la fois : les suivantes attendent (verrou fichier)."""
    import ctypes
    import msvcrt
    mci = ctypes.windll.winmm.mciSendStringW
    ETAT.mkdir(exist_ok=True)
    with open(ETAT / "lecture.lock", "a+b") as verrou:
        limite = time.time() + 180
        while True:
            try:
                verrou.seek(0)
                msvcrt.locking(verrou.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.time() > limite:
                    return
                time.sleep(0.2)
        drapeau = ETAT / "parle.flag"
        try:
            drapeau.touch()
            if mci(f'open "{chemin}" type mpegvideo alias jarvis', None, 0, None) == 0:
                mci(f"setaudio jarvis volume to {max(0, min(100, int(volume))) * 10}", None, 0, None)
                mci("play jarvis wait", None, 0, None)
                mci("close jarvis", None, 0, None)
        finally:
            drapeau.unlink(missing_ok=True)
            verrou.seek(0)
            msvcrt.locking(verrou.fileno(), msvcrt.LK_UNLCK, 1)


def parler(texte):
    """Exécuté dans le processus détaché."""
    r = reglages()
    if not r.get("active", True):
        return
    texte = couper(nettoyer(texte), r["max_caracteres"])
    if not texte:
        return
    chemin = synthetiser(texte, r)
    try:
        jouer(chemin, r.get("volume", 100))
    finally:
        os.remove(chemin)


def parler_detache(texte):
    ETAT.mkdir(exist_ok=True)
    fd, fichier = tempfile.mkstemp(prefix="texte_", suffix=".txt", dir=ETAT)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(texte)
    exe = Path(sys.executable)
    if WINDOWS and exe.with_name("pythonw.exe").exists():
        exe = exe.with_name("pythonw.exe")
    options = {"creationflags": 0x00000008 | 0x00000200 | 0x08000000} if WINDOWS else {"start_new_session": True}
    subprocess.Popen([str(exe), str(ICI / "jarvis.py"), "parle", fichier], cwd=str(ICI),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     close_fds=True, **options)


# --- Hooks : lire le tour en cours dans le transcript ----------------------------

def tour_en_cours(transcript):
    """(id du dernier message de l'utilisateur, textes écrits par Claude depuis, dernière entrée est un texte)."""
    tour, textes, dernier_texte = None, [], False
    with open(transcript, encoding="utf-8") as f:
        for ligne in f:
            try:
                e = json.loads(ligne)
            except ValueError:
                continue
            if e.get("isSidechain") or e.get("type") not in ("user", "assistant"):
                continue
            contenu = (e.get("message") or {}).get("content")
            if e["type"] == "user":
                humain = isinstance(contenu, str) or (
                    isinstance(contenu, list) and any(b.get("type") == "text" for b in contenu)
                    and not any(b.get("type") == "tool_result" for b in contenu))
                if humain and not e.get("isMeta"):
                    tour, textes = e.get("uuid"), []
                dernier_texte = False
                continue
            blocs = [b.get("text", "") for b in contenu or [] if isinstance(b, dict) and b.get("type") == "text"]
            blocs = [t for t in blocs if t.strip()]
            textes += blocs
            dernier_texte = bool(blocs) or (dernier_texte and not any(
                isinstance(b, dict) and b.get("type") == "tool_use" for b in contenu or []))
    return tour, textes, dernier_texte


def hook():
    donnees = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    evenement = donnees.get("hook_event_name")
    transcript = donnees.get("transcript_path")
    if not transcript or not Path(transcript).exists():
        return
    tour, textes, dernier_texte = tour_en_cours(transcript)
    if evenement == "Stop":
        for _ in range(6):   # le message final peut arriver dans le transcript juste après le hook
            if dernier_texte:
                break
            time.sleep(0.25)
            tour, textes, dernier_texte = tour_en_cours(transcript)
    if not tour:
        return
    ETAT.mkdir(exist_ok=True)
    fichier = ETAT / (re.sub(r"[^\w-]", "", donnees.get("session_id", "session")) + ".json")
    etat = json.loads(fichier.read_text(encoding="utf-8")) if fichier.exists() else {}
    if etat.get("tour") != tour:
        etat = {"tour": tour, "fin": False}

    if evenement == "Stop" and not etat["fin"] and textes:
        etat["fin"] = True
        r = reglages()
        if r.get("active", True) and r.get("micro", False):   # voix seulement si le micro du visuel est allumé
            parler_detache(ligne_voix(textes[-1]))
    fichier.write_text(json.dumps(etat, ensure_ascii=False), encoding="utf-8")


# --- Installation des hooks ------------------------------------------------------

def commande_hook():
    exe = Path(sys.executable)
    return f'"{exe.as_posix()}" "{(ICI / "jarvis.py").as_posix()}" hook'


def installer(retirer=False):
    reglages_cc = Path.home() / ".claude" / "settings.json"
    contenu = json.loads(reglages_cc.read_text(encoding="utf-8")) if reglages_cc.exists() else {}
    copie = reglages_cc.with_name("settings.avant-jarvis.json")
    if reglages_cc.exists() and not copie.exists():
        copie.write_text(reglages_cc.read_text(encoding="utf-8"), encoding="utf-8")
    hooks = contenu.setdefault("hooks", {})
    for evenement in ("PreToolUse", "Stop"):
        groupes = [g for g in hooks.get(evenement, [])
                   if not any("jarvis.py" in h.get("command", "") for h in g.get("hooks", []))]
        if not retirer and evenement == "Stop":   # PreToolUse : ancien hook du début de tour, retiré
            groupes.append({"hooks": [{"type": "command", "command": commande_hook(), "timeout": 10}]})
        if groupes:
            hooks[evenement] = groupes
        else:
            hooks.pop(evenement, None)
    reglages_cc.write_text(json.dumps(contenu, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("Hooks Jarvis " + ("retirés de " if retirer else "installés dans ") + str(reglages_cc))


def main():
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if action == "hook":
            hook()
        elif action == "parle":
            fichier = Path(sys.argv[2])
            texte = fichier.read_text(encoding="utf-8")
            fichier.unlink()
            parler(texte)
        elif action == "dis":
            parler(" ".join(sys.argv[2:]))
        elif action == "installer":
            installer()
        elif action == "desinstaller":
            installer(retirer=True)
        else:
            print(__doc__)
    except Exception as e:  # un hook ne doit jamais gêner Claude Code
        journal(f"{action} : {e}")
        if action in ("dis", "installer", "desinstaller"):
            raise


if __name__ == "__main__":
    main()
