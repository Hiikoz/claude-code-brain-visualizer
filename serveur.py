#!/usr/bin/env python3
"""Visuel-Cerveau : voir en direct le chemin de Claude dans le Cerveau.

    python serveur.py                  # lance le site sur http://127.0.0.1:4777 et ouvre le navigateur
    python serveur.py installer        # branche Claude Code sur le site (hooks dans ~/.claude/settings.json)
    python serveur.py demarrer         # (hook SessionStart) lance le serveur en arrière-plan s'il ne tourne pas
    python serveur.py --cerveau C:\\chemin\\vers\\Cerveau   # si le Cerveau n'est pas à côté de ce dossier

Claude Code envoie chacune de ses actions au site (hooks), le site les place sur la carte du Cerveau.
Sans dépendance : Python 3.8+. Le site n'écoute que sur ce PC (127.0.0.1).
"""
import argparse
import importlib.util
import json
import os
import queue
import re
import secrets
import shutil
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import musique  # mini-lecteur Apple Music (musique.py, à côté de ce fichier)
import pilote  # parler à Claude depuis le visuel (pilote.py, à côté de ce fichier)

ICI = Path(__file__).resolve().parent
PAGE = ICI / "page" / "index.html"
PORT = 4777
WINDOWS = os.name == "nt"
OUTILS_WEB = {"WebSearch", "WebFetch"}
JETON = re.compile(r"""[^\s"'`;|&<>()=,]+""")


# ---------- Cerveau : lecture des cartes ----------

def trouver_cerveau(chemin):
    if chemin:
        return Path(chemin).expanduser().resolve()
    if os.environ.get("CERVEAU"):
        return Path(os.environ["CERVEAU"]).expanduser().resolve()
    for nom in ("Cerveau", "cerveau"):
        p = ICI.parent / nom
        if (p / "projets" / "index.md").exists():
            return p.resolve()
    return None


def charger_outil(racine):
    """Réutilise outils/cerveau.py du Cerveau : même lecture des fiches que `verifie`."""
    spec = importlib.util.spec_from_file_location("cerveau_outil", racine / "outils" / "cerveau.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def descriptions_index(racine):
    res = {}
    try:
        texte = (racine / "projets" / "index.md").read_text(encoding="utf-8")
    except OSError:
        return res
    for m in re.finditer(r"^\|\s*`([\w-]+)`\s*\|\s*([^|]+)\|", texte, re.M):
        res[m.group(1)] = m.group(2).replace("**", "").strip()
    return res


def fichiers_cerveau(racine):
    res = []
    for p in racine.rglob("*"):
        rel = p.relative_to(racine).as_posix()
        if p.is_file() and not rel.startswith(".git/") and "__pycache__" not in rel:
            res.append(rel)
    return sorted(res)


def norm(chemin):
    """Chemin absolu comparable : barres obliques, minuscules sous Windows."""
    c = chemin.replace("\\", "/").rstrip("/")
    return c.lower() if WINDOWS else c


class Carte:
    def __init__(self, racine):
        self.racine = racine
        self.verrou = threading.Lock()
        self.dynamiques = {}  # nœuds ajoutés en route (fichiers touchés absents des fiches)
        self.signature = None
        self.reconstruire()

    def reconstruire(self):
        """Relit les fiches. Renvoie True si la carte a changé."""
        outil = charger_outil(self.racine)
        projets = outil.charger_projets()
        descr = descriptions_index(self.racine)
        fiches = {f"{d}/{p['id']}.md" for p in projets for d in ("projets", "journal")}
        noeuds = [{"id": "cerveau", "label": "Cerveau", "type": "racine", "parent": None,
                   "titre": "Le cerveau : règles, index et fiches des projets"}]
        for f in fichiers_cerveau(self.racine):
            if f not in fiches:
                noeuds.append({"id": "c:" + f, "label": f.split("/")[-1], "type": "regle",
                               "parent": "cerveau", "titre": f})
        infos = []
        for p in projets:
            pid = p["id"]
            noeuds.append({"id": "p:" + pid, "label": pid, "type": "projet", "parent": "cerveau",
                           "titre": descr.get(pid, p["depot"]), "fiche": f"projets/{pid}.md"})
            absents = set(p.get("absents", []))
            cites = [c for c in outil.chemins_cites(outil.lire_fiche(pid)) if c not in absents]
            for c in cites:
                nom = c.rstrip("/").split("/")[-1] + ("/" if c.endswith("/") else "")
                noeuds.append({"id": f"p:{pid}:{c}", "label": nom,
                               "type": "dossier" if c.endswith("/") else "fichier",
                               "parent": "p:" + pid, "titre": f"{pid} › {c}"})
            infos.append({"id": pid, "depot": p["depot"], "dans_cerveau": bool(p.get("dans_cerveau")),
                          "clone": outil.trouver_clone(p), "cites": cites})
        noeuds.append({"id": "x:web", "label": "Internet", "type": "special", "parent": "cerveau",
                       "titre": "Recherches et pages web"})
        noeuds.append({"id": "x:ailleurs", "label": "Hors carte", "type": "special", "parent": "cerveau",
                       "titre": "Actions qui ne touchent aucun fichier connu du Cerveau"})
        signature = json.dumps(noeuds, sort_keys=True)
        with self.verrou:
            self.noeuds = noeuds
            self.ids = {n["id"] for n in noeuds}
            self.projets = infos
            change = signature != self.signature
            self.signature = signature
        return change

    def tous_les_noeuds(self):
        with self.verrou:
            return self.noeuds + [n for i, n in self.dynamiques.items() if i not in self.ids]

    # --- d'un chemin de fichier vers un nœud de la carte ---

    def _ajouter(self, nid, label, parent, titre, ajouts):
        with self.verrou:
            if nid in self.ids or nid in self.dynamiques:
                return
            n = {"id": nid, "label": label, "type": "nouveau", "parent": parent, "titre": titre}
            self.dynamiques[nid] = n
        ajouts.append(n)

    def _dans_projet(self, pid, cites, rel, ajouts):
        rel = rel.strip("/")
        if not rel or rel == ".git" or rel.startswith(".git/"):
            return "p:" + pid, pid
        if rel in cites:
            return f"p:{pid}:{rel}", f"{pid} › {rel}"
        base = rel.split("/")[-1]
        if base in cites:
            return f"p:{pid}:{base}", f"{pid} › {rel}"
        for c in cites:  # un dossier cité couvre ses fichiers, sauf un dossier de premier niveau (trop large)
            if c.endswith("/") and "/" in c.rstrip("/") and (rel + "/").startswith(c):
                return f"p:{pid}:{c}", f"{pid} › {rel}"
        if any(c.startswith(rel + "/") for c in cites):
            return "p:" + pid, f"{pid} › {rel}/"
        nid = f"p:{pid}:{rel}"
        self._ajouter(nid, base, "p:" + pid, f"{pid} › {rel} (absent de la fiche)", ajouts)
        return nid, f"{pid} › {rel}"

    def resoudre_chemin(self, chemin, ajouts):
        """Renvoie (id du nœud, chemin à afficher) ou (None, None)."""
        c = norm(chemin)
        racine = norm(str(self.racine))
        if c == racine or c.startswith(racine + "/"):
            rel = chemin.replace("\\", "/")[len(racine):].strip("/")
            return self._dans_cerveau(rel, ajouts)
        segments = chemin.replace("\\", "/").split("/")
        bas = [s.lower() for s in segments]
        for p in self.projets:
            if p["dans_cerveau"]:
                continue
            candidats = []
            if p["clone"]:
                cl = norm(str(p["clone"]))
                if c == cl or c.startswith(cl + "/"):
                    candidats.append(chemin.replace("\\", "/")[len(cl):])
            nom = p["depot"].split("/")[1].lower()
            if nom in bas:
                i = len(bas) - 1 - bas[::-1].index(nom)
                candidats.append("/".join(segments[i + 1:]))
            if candidats:
                return self._dans_projet(p["id"], p["cites"], candidats[0], ajouts)
        # Autre copie du Cerveau (dossier nommé Cerveau)
        if "cerveau" in bas:
            i = len(bas) - 1 - bas[::-1].index("cerveau")
            return self._dans_cerveau("/".join(segments[i + 1:]), ajouts)
        return None, None

    def _dans_cerveau(self, rel, ajouts):
        rel = rel.strip("/")
        if not rel or rel == ".git" or rel.startswith(".git/"):
            return "cerveau", "Cerveau"
        m = re.match(r"^(projets|journal)/([\w-]+)\.md$", rel)
        if m and f"p:{m.group(2)}" in self.ids:
            return f"p:{m.group(2)}", f"{'fiche' if m.group(1) == 'projets' else 'journal'} {m.group(2)}"
        for p in self.projets:  # projet qui vit sur une branche du Cerveau
            if p["dans_cerveau"] and any(rel == c.rstrip("/") or (rel + "/").startswith(c) for c in p["cites"]):
                return self._dans_projet(p["id"], p["cites"], rel, ajouts)
        if "c:" + rel in self.ids:
            return "c:" + rel, rel
        if any(i.startswith("c:" + rel + "/") for i in self.ids) or rel in ("projets", "outils", "journal"):
            return "cerveau", rel + "/"
        self._ajouter("c:" + rel, rel.split("/")[-1], "cerveau", rel + " (nouveau)", ajouts)
        return "c:" + rel, rel

    def projet_cite(self, textes):
        for t in textes:
            bas = t.lower()
            for p in self.projets:
                for mot in (p["id"], p["depot"].split("/")[1]):
                    if re.search(r"(?<![\w-])" + re.escape(mot.lower()) + r"(?![\w-])", bas):
                        return "p:" + p["id"], p["id"]
        return None, None


# ---------- Des événements des hooks aux étapes affichées ----------

def court(texte, n=110):
    texte = " ".join(str(texte).split())
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def absolu(chemin, cwd):
    chemin = chemin.strip().strip("'\"")
    if WINDOWS:
        m = re.match(r"^/([a-zA-Z])(/|$)", chemin)  # /c/Users/... (Git Bash)
        if m:
            chemin = m.group(1) + ":/" + chemin[3:]
    chemin = os.path.expanduser(chemin)
    if not os.path.isabs(chemin) and cwd:
        chemin = os.path.join(cwd, chemin)
    return os.path.normpath(chemin)


def textes(valeur):
    if isinstance(valeur, str):
        yield valeur
    elif isinstance(valeur, dict):
        for v in valeur.values():
            yield from textes(v)
    elif isinstance(valeur, list):
        for v in valeur:
            yield from textes(v)


RANG = {"racine": 1, "special": 1, "projet": 2}


def decrire(outil, ti):
    """(icône, verbe, cible, détail) d'une action, sans le nœud."""
    g = lambda k: str(ti.get(k) or "") if isinstance(ti, dict) else ""
    if outil == "Read":
        return "📖", "Lit", g("file_path"), ""
    if outil == "Write":
        return "🆕", "Écrit", g("file_path"), ""
    if outil in ("Edit", "MultiEdit"):
        return "✏️", "Modifie", g("file_path"), ""
    if outil == "NotebookEdit":
        return "✏️", "Modifie", g("notebook_path"), ""
    if outil == "Grep":
        return "🔎", "Cherche", f"« {court(g('pattern'), 60)} »", g("path") or g("glob")
    if outil == "Glob":
        return "🗂️", "Liste", f"« {court(g('pattern'), 60)} »", g("path")
    if outil in ("Bash", "PowerShell"):
        return "⌨️", "Lance", court(g("description") or g("command"), 90), court(g("command"), 400)
    if outil == "WebSearch":
        return "🌐", "Cherche sur le web", f"« {court(g('query'), 80)} »", ""
    if outil == "WebFetch":
        return "🌐", "Lit la page", court(g("url"), 90), court(g("prompt"), 200)
    if outil in ("Task", "Agent"):
        return "🤖", "Confie à un agent", court(g("description"), 80), court(g("prompt"), 300)
    if outil == "TodoWrite":
        return "📝", "Met à jour", "sa liste de tâches", ""
    if outil == "Skill":
        return "🧩", "Utilise", g("skill") or g("command"), ""
    if outil == "Artifact":
        action = g("action") or "publish"
        nom = g("title") or g("label") or os.path.basename(g("file_path")) or court(g("url"), 80)
        verbe = {"publish": "Publie l'artefact", "read": "Lit l'artefact", "list": "Liste les artefacts",
                 "delete": "Supprime l'artefact", "open": "Ouvre l'artefact"}.get(action, f"Artefact ({action})")
        return "🖼️", verbe, nom, court(json.dumps(ti, ensure_ascii=False), 300)
    if outil.startswith("mcp__"):
        parties = outil.split("__")
        return "🧩", "Outil", " · ".join(parties[1:3]), court(json.dumps(ti, ensure_ascii=False), 300)
    return "⚙️", outil, "", court(json.dumps(ti, ensure_ascii=False), 300) if ti else ""


def localiser(carte, outil, ti, cwd, ajouts):
    """Nœud de la carte touché par une action : chemin explicite > chemin dans une commande > projet cité."""
    if outil in OUTILS_WEB:
        return "x:web", None
    ti = ti if isinstance(ti, dict) else {}
    chemins = [ti[k] for k in ("file_path", "notebook_path", "path") if isinstance(ti.get(k), str) and ti[k]]
    if outil in ("Bash", "PowerShell") and isinstance(ti.get("command"), str):
        for jeton in JETON.findall(ti["command"]):
            if jeton.startswith("-") or "://" in jeton:
                continue
            # Dans une commande, seuls les chemins qui existent comptent (pas les mots comme « e.g. »)
            if ("/" in jeton or "\\" in jeton or re.search(r"\.[A-Za-z]\w{0,11}$", jeton)) \
                    and os.path.exists(absolu(jeton, cwd)):
                chemins.append(jeton)
    meilleur, rang_max = (None, None), 0
    for c in chemins:
        nid, aff = carte.resoudre_chemin(absolu(c, cwd), ajouts)
        if not nid:
            continue
        rang = RANG.get(type_de(carte, nid), 3)
        if rang > rang_max:
            meilleur, rang_max = (nid, aff), rang
        if rang == 3:
            break
    if rang_max < 2:
        nid, aff = carte.projet_cite(textes(ti))
        if nid:
            return nid, aff
    if meilleur[0]:
        return meilleur
    if outil in ("Grep", "Glob", "Bash", "PowerShell") and cwd:
        nid, aff = carte.resoudre_chemin(absolu(cwd, None), ajouts)
        if nid:
            return nid, None
    return "x:ailleurs", None


def type_de(carte, nid):
    for n in carte.tous_les_noeuds():
        if n["id"] == nid:
            return n["type"]
    return None


class Etat:
    def __init__(self, carte):
        self.carte = carte
        self.evenements = deque(maxlen=3000)
        self.abonnes = []
        self.verrou = threading.Lock()
        self.traitement = threading.Lock()  # un événement à la fois, dans l'ordre d'arrivée
        self.numero = 0
        self.compteur = None  # pilote.Compteur : consommation du forfait
        self.musique = None  # musique.Musique : mini-lecteur Apple Music
        self.alertes = None  # Alertes : alertes du tableau par projet (étoiles qui clignotent)

    def diffuser(self, message):
        donnees = json.dumps(message, ensure_ascii=False)
        with self.verrou:
            for q in list(self.abonnes):
                q.put(donnees)

    def recevoir(self, h):
        with self.traitement:
            self._recevoir(h)

    def _recevoir(self, h):
        nom = h.get("hook_event_name")
        session = str(h.get("session_id", ""))[:8]
        cwd = h.get("cwd") or ""
        try:
            if self.carte.reconstruire():
                self.diffuser({"genre": "carte", "noeuds": self.carte.tous_les_noeuds()})
        except Exception as e:  # une fiche en cours d'écriture ne doit pas arrêter le site
            print("Carte non relue :", e, file=sys.stderr)
        ev = {"t": int(time.time() * 1000), "session": session}
        if nom == "UserPromptSubmit":
            ev.update(type="question", texte=court(h.get("prompt", ""), 600))
        elif nom == "SessionStart":
            ev.update(type="session", texte={"startup": "Nouvelle session", "resume": "Session reprise",
                                             "clear": "Session effacée (/clear)",
                                             "compact": "Conversation résumée"}.get(h.get("source"), "Session"))
        elif nom == "Stop":
            ev.update(type="fin", texte="Réponse terminée")
        elif nom == "PreToolUse":
            outil = h.get("tool_name", "")
            ti = h.get("tool_input") or {}
            icone, verbe, cible, detail = decrire(outil, ti)
            ajouts = []
            nid, aff = localiser(self.carte, outil, ti, cwd, ajouts)
            if aff and verbe in ("Lit", "Écrit", "Modifie"):
                cible = aff
            elif cible and ("/" in cible or "\\" in cible) and verbe in ("Lit", "Écrit", "Modifie"):
                cible = cible.replace("\\", "/").split("/")[-1]
            ev.update(type="action", outil=outil, icone=icone, verbe=verbe, cible=cible, detail=detail,
                      lieu=aff or "", noeud=nid, ajouts=ajouts)
        else:
            return
        if self.compteur:
            self.compteur.rafraichir()
        with self.verrou:
            self.numero += 1
            ev["n"] = self.numero
            self.evenements.append(ev)
        self.diffuser({"genre": "evenement", "evenement": ev})


# ---------- Hooks de Claude Code ----------

def commande_hook(port):
    return (f'curl -s -m 2 -X POST -H "Content-Type: application/json" '
            f'--data-binary @- http://127.0.0.1:{port}/evenement')


def commande_demarrage(port):
    """Hook SessionStart : lance le serveur s'il ne tourne pas, puis lui transmet l'événement."""
    exe = Path(sys.executable).as_posix()
    return f'"{exe}" "{(ICI / "serveur.py").as_posix()}" demarrer --port {port}'


EVENEMENTS_HOOK = {"UserPromptSubmit": None, "PreToolUse": "*", "Stop": None}


def serveur_actif(port):
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/etat", timeout=1) as r:
            return r.status == 200
    except Exception:
        return False


def lancer_detache(port, cerveau):
    """Serveur lancé en arrière-plan, sans fenêtre, qui survit au processus qui le lance."""
    import subprocess
    exe = Path(sys.executable)
    sans_console = exe.with_name("pythonw.exe")
    if WINDOWS and sans_console.exists():
        exe = sans_console
    args = [str(exe), str(ICI / "serveur.py"), "--sans-navigateur", "--port", str(port)]
    if cerveau:
        args += ["--cerveau", str(cerveau)]
    options = {}
    if WINDOWS:
        options["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        options["start_new_session"] = True
    subprocess.Popen(args, cwd=str(ICI), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, close_fds=True, **options)


def demarrer(port, cerveau):
    """Appelé par le hook SessionStart. N'écrit rien sur la sortie : Claude Code l'ajouterait au contexte."""
    import subprocess
    import urllib.request
    corps = b""
    try:
        corps = sys.stdin.buffer.read()
    except Exception:
        pass
    if not serveur_actif(port):
        lancer_detache(port, cerveau)
        for _ in range(40):
            if serveur_actif(port):
                break
            time.sleep(0.1)
    if corps:
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/evenement", data=corps,
                                         headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=2).close()
        except Exception:
            pass
    return 0


def fichier_settings():
    return Path.home() / ".claude" / "settings.json"


def hooks_installes(port):
    try:
        return commande_hook(port) in fichier_settings().read_text(encoding="utf-8")
    except OSError:
        return False


def installer(port):
    chemin = fichier_settings()
    reglages = {}
    if chemin.exists():
        try:
            reglages = json.loads(chemin.read_text(encoding="utf-8-sig") or "{}")
        except json.JSONDecodeError as e:
            print(f"{chemin} n'est pas un JSON valide ({e}) : rien n'a été modifié.")
            return 1
        copie = chemin.with_name("settings.avant-visuel-cerveau.json")
        if not copie.exists():
            shutil.copy2(chemin, copie)
            print(f"Copie de sécurité : {copie}")
    cmd = commande_hook(port)
    hooks = reglages.setdefault("hooks", {})
    ajoutes = 0
    # SessionStart : l'ancien hook curl est remplacé par le démarrage automatique du serveur
    ancien = hooks.get("SessionStart", [])
    for groupe in ancien:
        groupe["hooks"] = [h for h in groupe.get("hooks", []) if h.get("command") != cmd]
    hooks["SessionStart"] = [g for g in ancien if g.get("hooks")]
    a_installer = [("SessionStart", None, commande_demarrage(port), 10)]
    a_installer += [(e, m, cmd, 5) for e, m in EVENEMENTS_HOOK.items()]
    for evenement, matcher, commande, delai in a_installer:
        liste = hooks.setdefault(evenement, [])
        if any(h.get("command") == commande for groupe in liste for h in groupe.get("hooks", [])):
            continue
        groupe = {"hooks": [{"type": "command", "command": commande, "timeout": delai}]}
        if matcher:
            groupe = {"matcher": matcher, **groupe}
        liste.append(groupe)
        ajoutes += 1
    chemin.parent.mkdir(parents=True, exist_ok=True)
    chemin.write_text(json.dumps(reglages, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{ajoutes} hook(s) ajouté(s) dans {chemin}." if ajoutes else "Hooks déjà installés.")
    print("Les nouvelles sessions Claude Code enverront leurs actions au site.")
    return 0


# ---------- Serveur web ----------

def dossiers_proposes(carte):
    """Dossiers où ouvrir une session : le Cerveau puis les clones des projets."""
    res = [{"nom": "Cerveau", "chemin": str(carte.racine)}]
    for p in carte.projets:
        if p["clone"] and not p["dans_cerveau"] and Path(str(p["clone"])).is_dir():
            res.append({"nom": p["id"], "chemin": str(p["clone"])})
    return res


# ---------- Jarvis : voix de Claude (dossier jarvis/ de ce dépôt, sinon Jarvis à côté) ----------

JARVIS = Path(os.environ.get("JARVIS") or (ICI / "jarvis" if (ICI / "jarvis" / "jarvis.py").exists() else ICI.parent / "Jarvis"))
JARVIS_CLES = {"active": bool, "micro": bool,"voix": str, "vitesse": str, "hauteur": str, "volume": int}


def jarvis_config():
    f = JARVIS / "config.json"
    if not f.exists() and (JARVIS / "config.exemple.json").exists():  # premier lancement : réglages par défaut
        f.write_bytes((JARVIS / "config.exemple.json").read_bytes())
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def jarvis_regler(d):
    """Change seulement les réglages connus de config.json de Jarvis."""
    conf = jarvis_config()
    if conf is None:
        raise ValueError("Jarvis introuvable (dossier jarvis/ de ce dépôt).")
    for cle, type_ in JARVIS_CLES.items():
        if cle in d and isinstance(d[cle], type_) and not (type_ is int and isinstance(d[cle], bool)):
            if cle == "volume" and not 0 <= d[cle] <= 100:
                raise ValueError("Volume entre 0 et 100.")
            if type_ is str and not re.fullmatch(r"[\w+\-%. ]{1,60}", d[cle]):
                raise ValueError(f"Valeur refusée : {cle}")
            conf[cle] = d[cle]
    (JARVIS / "config.json").write_text(json.dumps(conf, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return conf


def jarvis_tester(texte):
    """Fait dire une phrase à Jarvis (Python du PATH : c'est lui qui a edge-tts), sans fenêtre."""
    import subprocess
    exe = shutil.which("python") or sys.executable
    options = {"creationflags": 0x08000000} if WINDOWS else {}
    subprocess.Popen([exe, str(JARVIS / "jarvis.py"), "dis", texte[:300]], cwd=str(JARVIS),
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)


def lancer_cerveau(racine, *args):
    """Lance `cerveau.py <args>` sans fenêtre CMD et renvoie sa sortie (None si échec)."""
    import subprocess
    options = {"creationflags": 0x08000000} if WINDOWS else {}
    # python.exe (console cachée par CREATE_NO_WINDOW, héritée par les `git` lancés par cerveau.py) et non
    # pythonw.exe : sans console, chaque `git` ouvrirait sa propre fenêtre CMD.
    exe = Path(sys.executable)
    if WINDOWS and exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")
    try:
        r = subprocess.run([str(exe), str(racine / "outils" / "cerveau.py"), *args], cwd=str(racine),
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=90, **options)
        return r.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return None


def tableau(racine):
    """Bouton « Tableau » : régénère tableau.md du Cerveau (`cerveau.py tableau --ecrire`) et renvoie son texte."""
    lancer_cerveau(racine, "tableau", "--ecrire")  # en cas d'échec : la dernière version écrite (routine de nuit)
    f = racine / "tableau.md"
    if not f.exists():
        return {"texte": "", "date": None, "donnees": None}
    texte = f.read_text(encoding="utf-8")
    return {"texte": texte, "date": time.strftime("%Y-%m-%d %H:%M", time.localtime(f.stat().st_mtime)),
            "donnees": donnees_du_tableau(racine, texte)}


def infos_fiche(racine, pid):
    """(nom, rôle) lus dans projets/<pid>.md : titre sans « (id) » et puce « Rôle » (lignes de suite comprises)."""
    f = racine / "projets" / f"{pid}.md"
    if not f.exists():
        return pid, ""
    nom, role, dans_role = pid, [], False
    for l in f.read_text(encoding="utf-8").splitlines():
        if l.startswith("# ") and nom == pid:
            nom = re.sub(r"\s*\([\w-]+\)\s*$", "", l[2:]).strip() or pid
        elif l.startswith("- **Rôle**"):
            role, dans_role = [l.split(":", 1)[-1].strip()], True
        elif dans_role and l.startswith("  ") and l.strip():
            role.append(l.strip())
        elif dans_role:
            break
    return nom, " ".join(role)


def journal_recent(racine, pid, n=3):
    """Les n dernières lignes datées de journal/<pid>.md, la plus récente d'abord : [{date, texte}]."""
    f = racine / "journal" / f"{pid}.md"
    if not f.exists():
        return []
    lignes = [m.groups() for m in (re.match(r"^- (\d{4}-\d\d-\d\d) : (.+)$", l.strip())
                                   for l in f.read_text(encoding="utf-8").splitlines()) if m]
    return [{"date": d, "texte": t} for d, t in reversed(lignes[-n:])]


def donnees_du_tableau(racine, texte):
    """tableau.md découpé pour le panneau : projets (ligne du tableau + nom, rôle, journal, points ouverts),
    sauvegardes et cohérence (puces)."""
    projets, sections, courante = [], {}, None
    for l in (texte or "").splitlines():
        if l.startswith("## "):
            courante = sections.setdefault(l[3:].strip(), [])
            continue
        m = re.match(r"^\|\s*`([\w-]+)`\s*\|", l)
        if m and courante is None:
            cols = [c.strip() for c in l.split("|")]
            if len(cols) < 8:
                continue
            pid = m.group(1)
            nom, role = infos_fiche(racine, pid)
            projets.append({
                "id": pid, "nom": nom, "role": role, "visibilite": cols[2],
                "fiche": cols[3] if cols[3] != "?" else None, "commit": cols[4] if cols[4] != "?" else None,
                "alertes": [a.strip() for a in cols[5].split(" ; ") if a.strip() and cols[5] != "RAS"],
                "ameliorations": [a.strip() for a in cols[6].split(" ; ") if a.strip() and cols[6] != "-"],
                "ouverts": [], "journal": journal_recent(racine, pid)})
        elif courante is not None and l.startswith("- "):
            courante.append(l[2:].strip())
    par_id = {p["id"]: p for p in projets}
    for cle, puces in sections.items():
        if cle.startswith("Points ouverts"):
            for p in puces:
                m = re.match(r"^\*\*([\w-]+)\*\* : (.+)$", p)
                if m and m.group(1) in par_id:
                    par_id[m.group(1)]["ouverts"].append(m.group(2))
    try:
        outil = charger_outil(racine)
        depots = {p["id"]: p for p in outil.charger_projets()}
    except Exception:  # Cerveau illisible : pas d'estimation, le reste du tableau s'affiche
        outil, depots = None, {}
    for p in projets:
        clone = outil.trouver_clone(depots[p["id"]]) if outil and p["id"] in depots else None
        p["tokens"] = economie_tokens(racine, p["id"], clone)
    trouver = lambda debut: next((v for k, v in sections.items() if k.startswith(debut)), [])
    return {"projets": projets, "sauvegardes": trouver("Sauvegardes"), "coherence": trouver("Cohérence")}


# Estimation théorique des tokens économisés grâce aux cartes (affichée dans le tableau de bord).
# Sans carte, une tâche commence par explorer le dépôt : arborescence, README, puis lecture de quelques
# fichiers de code de taille médiane pour trouver le bon. Avec la carte : la fiche, puis directement le bon fichier (lu dans les deux cas).
OCTETS_PAR_TOKEN = 4          # ordre de grandeur pour du code et du texte
TOKENS_PAR_CHEMIN = 12        # une ligne de l'arborescence
FICHIERS_EXPLORES = 5         # fichiers lus à tort avant de trouver le bon
SORTIE_OU = 400               # sortie de `cerveau.py ou`
DOSSIERS_IGNORES = {".git", "node_modules", "__pycache__", "dist", "build", ".venv", "venv", ".expo", ".next", "ios", "android"}
EXT_CODE = {"py", "js", "mjs", "ts", "tsx", "jsx", "html", "css", "lua", "mq5", "mqh", "pine", "gs", "sql", "ps1", "bat", "sh", "json", "md"}


def economie_tokens(racine, pid, clone):
    """{par_tache, taches, total, sans, avec} : tokens d'exploration évités par tâche (estimation), multipliés par
    le nombre de tâches du journal (lignes datées, hors « fiche créée »). None si le projet n'est pas cloné."""
    if clone is None or not Path(clone).is_dir():
        return None
    nb, tailles, readme = 0, [], 0
    for dossier, sous, fichiers in os.walk(clone):
        sous[:] = [d for d in sous if d not in DOSSIERS_IGNORES]
        for nom in fichiers:
            nb += 1
            ext = nom.rsplit(".", 1)[-1].lower() if "." in nom else ""
            if ext not in EXT_CODE:
                continue
            try:
                t = os.path.getsize(os.path.join(dossier, nom))
            except OSError:
                continue
            if nom.lower() == "readme.md" and dossier == str(clone):
                readme = t
            elif ext not in ("json", "md"):  # fichier de code typique : médiane (les gros fichiers générés ne pèsent pas)
                tailles.append(t)
    tailles.sort()
    moyen = tailles[len(tailles) // 2] if tailles else 0
    sans = int(nb * TOKENS_PAR_CHEMIN + readme / OCTETS_PAR_TOKEN + FICHIERS_EXPLORES * moyen / OCTETS_PAR_TOKEN)
    fiche = racine / "projets" / f"{pid}.md"
    avec = int((fiche.stat().st_size if fiche.exists() else 0) / OCTETS_PAR_TOKEN + SORTIE_OU)
    j = racine / "journal" / f"{pid}.md"
    taches = sum(1 for l in (j.read_text(encoding="utf-8").splitlines() if j.exists() else [])
                 if re.match(r"^- \d{4}-\d\d-\d\d : ", l.strip()) and "fiche créée" not in l)
    par_tache = max(0, sans - avec)
    return {"par_tache": par_tache, "taches": taches, "total": par_tache * taches, "sans": sans, "avec": avec}


def alertes_du_tableau(texte):
    """{projet: [alertes]} lu dans la colonne « Alertes » du tableau (les projets « RAS » sont absents)."""
    res = {}
    for l in (texte or "").splitlines():
        m = re.match(r"^\|\s*`([\w-]+)`\s*\|", l)
        if not m:
            continue
        cols = [c.strip() for c in l.split("|")]
        if len(cols) > 5 and cols[5] and cols[5] != "RAS":
            res[m.group(1)] = [a.strip() for a in cols[5].split(" ; ") if a.strip()]
    return res


class Alertes:
    """Alertes du tableau par projet, pour faire clignoter leur étoile. Relues au démarrage dans tableau.md,
    puis recalculées toutes les 10 min par `cerveau.py tableau` (sans --ecrire : le Cerveau n'est pas modifié)."""
    PERIODE = 600

    def __init__(self, racine, diffuser):
        self.racine, self.diffuser = racine, diffuser
        self.dernier = {}
        self.arret = threading.Event()
        f = racine / "tableau.md"
        if f.exists():
            self.dernier = alertes_du_tableau(f.read_text(encoding="utf-8"))
        threading.Thread(target=self._boucle, daemon=True).start()

    def mettre_a_jour(self, texte):
        nouveau = alertes_du_tableau(texte)
        if nouveau != self.dernier:
            self.dernier = nouveau
            self.diffuser({"genre": "alertes", "alertes": nouveau})

    def _boucle(self):
        attente = 5  # premier calcul peu après le démarrage, puis toutes les 10 min
        while not self.arret.wait(attente):
            attente = self.PERIODE
            texte = lancer_cerveau(self.racine, "tableau")
            if texte and "| Projet |" in texte:
                self.mettre_a_jour(texte)

    def arreter(self):
        self.arret.set()


ACTIONS_CHAT = {"nouvelle", "reprendre", "envoyer", "interrompre", "autorisation", "mode", "modele", "effort",
                "connecteur", "connecteurs", "fermer", "supprimer"}


def action_chat(pilote_, carte, action, d):
    """Une action venue du panneau de discussion. Renvoie le corps JSON de la réponse."""
    if action == "nouvelle":
        s = pilote_.nouvelle(d.get("cwd") or str(carte.racine), d.get("modele"), d.get("effort"),
                             d.get("mode") or "auto")
        return {"id": s.id}
    if action == "reprendre":
        return {"id": pilote_.reprendre(d.get("id"), d.get("mode") or "auto").id}
    if action == "supprimer":
        pilote_.supprimer(d.get("id"))
        return {"ok": True}
    s = pilote_.session(d.get("id"))
    if not s:
        raise ValueError("Session inconnue.")
    if action == "envoyer":
        texte = str(d.get("texte") or "").strip()
        fichiers = [f for f in (d.get("fichiers") or []) if isinstance(f, dict)]
        if not texte and not fichiers:
            raise ValueError("Message vide.")
        s.envoyer(texte, fichiers)
    elif action == "interrompre":
        s.interrompre()
    elif action == "autorisation":
        if not s.repondre(d.get("demande"), d.get("decision"), d.get("reponses")):
            raise ValueError("Cette demande n'attend plus de réponse.")
    elif action == "mode":
        s.changer_mode(d.get("mode"))
    elif action == "modele":
        s.changer_modele(d.get("modele"))
    elif action == "effort":
        if not s.changer_effort(d.get("effort")):
            raise ValueError("Effort inconnu.")
    elif action == "connecteur":
        s.basculer_connecteur(d.get("nom"), d.get("actif"))
    elif action == "connecteurs":
        s.rafraichir_connecteurs()
    elif action == "fermer":
        pilote_.fermer(s.id, bool(d.get("oublier")))
    return {"ok": True}


def creer_gestionnaire(etat, port, pilote_, jeton, redemarrer=None):
    hotes = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origines = {f"http://{h}" for h in hotes}

    class Gestionnaire(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _local(self):
            """Refuse les pages d'autres sites (Origin) et le DNS rebinding (Host)."""
            if self.headers.get("Host", "") not in hotes:
                return False
            origine = self.headers.get("Origin")
            return origine is None or origine in origines

        def _autorise(self):
            return self._local() and secrets.compare_digest(self.headers.get("X-Jeton", ""), jeton)

        def _json(self, code, obj):
            self._envoyer(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _envoyer(self, code, corps=b"", type_="application/json; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", type_)
            self.send_header("Content-Length", str(len(corps)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if corps:
                self.wfile.write(corps)

        def do_GET(self):
            chemin = self.path.split("?")[0]
            if chemin in ("/", "/index.html"):
                if not self._local():
                    return self._envoyer(403, b"{}")
                page = PAGE.read_bytes().replace(b"<head>", f'<head>\n<meta name="jeton" content="{jeton}">'
                                                 .encode("utf-8"), 1)
                self._envoyer(200, page, "text/html; charset=utf-8")
            elif chemin.startswith("/chat/"):
                if not self._autorise():
                    return self._envoyer(403, b"{}")
                if chemin == "/chat/etat":
                    self._json(200, pilote_.etat())
                elif chemin == "/chat/sessions":
                    actives = set(pilote_.sessions)
                    self._json(200, [s for s in pilote.sessions_disque() if s["id"] not in actives])
                elif chemin == "/chat/dossiers":
                    self._json(200, dossiers_proposes(etat.carte))
                elif chemin.startswith("/chat/image/") and (img := pilote_.image(chemin[len("/chat/image/"):])):
                    self._envoyer(200, img[1], img[0])
                else:
                    self._envoyer(404, b"{}")
            elif chemin.startswith("/jarvis/"):
                if not self._autorise():
                    return self._envoyer(403, b"{}")
                if chemin == "/jarvis/config":
                    self._json(200, {"config": jarvis_config()})
                elif chemin == "/jarvis/parle":
                    self._json(200, {"parle": (JARVIS / "etat" / "parle.flag").exists()})
                else:
                    self._envoyer(404, b"{}")
            elif chemin == "/tableau":
                if not self._autorise():
                    return self._envoyer(403, b"{}")
                t = tableau(etat.carte.racine)
                if etat.alertes:
                    etat.alertes.mettre_a_jour(t["texte"])
                self._json(200, t)
            elif not self._local():
                self._envoyer(403, b"{}")
            elif chemin == "/musique/pochette":
                img = etat.musique.image() if etat.musique else None
                self._envoyer(200, img[1], img[0]) if img else self._envoyer(404, b"{}")
            elif chemin == "/etat":
                corps = {"noeuds": etat.carte.tous_les_noeuds(), "evenements": list(etat.evenements),
                         "hooks": hooks_installes(port), "cerveau": str(etat.carte.racine),
                         "conso": etat.compteur.dernier if etat.compteur else None,
                         "musique": etat.musique.dernier if etat.musique else None,
                         "alertes": etat.alertes.dernier if etat.alertes else {}}
                self._envoyer(200, json.dumps(corps, ensure_ascii=False).encode("utf-8"))
            elif chemin == "/flux":
                self._flux()
            else:
                self._envoyer(404, b"{}")

        def _flux(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            q = queue.Queue()
            with etat.verrou:
                etat.abonnes.append(q)
            try:
                self.wfile.write(b": ok\n\n")
                self.wfile.flush()
                while True:
                    try:
                        donnees = q.get(timeout=15)
                        self.wfile.write(f"data: {donnees}\n\n".encode("utf-8"))
                    except queue.Empty:
                        self.wfile.write(b": .\n\n")
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with etat.verrou:
                    if q in etat.abonnes:
                        etat.abonnes.remove(q)
                self.close_connection = True

        def do_POST(self):
            taille = int(self.headers.get("Content-Length") or 0)
            corps = self.rfile.read(taille) if taille else b""
            if self.path.startswith("/chat/"):
                action = self.path[len("/chat/"):].split("?")[0]
                if not self._autorise():
                    return self._envoyer(403, b"{}")
                if action == "redemarrer" and redemarrer:
                    self._json(200, {"ok": True})
                    threading.Thread(target=redemarrer, daemon=False).start()  # sinon hérite du daemon du gestionnaire
                    return
                if action not in ACTIONS_CHAT:
                    return self._envoyer(404, b"{}")
                try:
                    d = json.loads(corps.decode("utf-8") or "{}")
                    self._json(200, action_chat(pilote_, etat.carte, action, d))
                except ValueError as e:
                    self._json(400, {"erreur": str(e)})
                except Exception as e:
                    self._json(500, {"erreur": f"{type(e).__name__} : {e}"})
                return
            if self.path.startswith("/jarvis/"):
                if not self._autorise():
                    return self._envoyer(403, b"{}")
                try:
                    d = json.loads(corps.decode("utf-8") or "{}")
                    if self.path == "/jarvis/config":
                        return self._json(200, {"config": jarvis_regler(d)})
                    if self.path == "/jarvis/tester":
                        jarvis_tester(str(d.get("texte") or "Bonjour, je suis prêt."))
                        return self._json(200, {"ok": True})
                    return self._envoyer(404, b"{}")
                except ValueError as e:
                    return self._json(400, {"erreur": str(e)})
            if self.path == "/musique/commande":
                if not self._autorise() or not etat.musique:
                    return self._envoyer(403, b"{}")
                try:
                    etat.musique.commande(json.loads(corps.decode("utf-8") or "{}").get("action"))
                    return self._json(200, {"ok": True})
                except (ValueError, AttributeError) as e:
                    return self._json(400, {"erreur": str(e)})
            if self.path != "/evenement" or not self._local():
                return self._envoyer(404, b"{}")
            # 204 sans contenu : rien n'est renvoyé à Claude Code par le hook
            self._envoyer(204)
            try:
                etat.recevoir(json.loads(corps.decode("utf-8", "replace") or "{}"))
            except Exception as e:
                print("Événement ignoré :", e, file=sys.stderr)

    return Gestionnaire


def main(argv):
    ap = argparse.ArgumentParser(description="Visuel-Cerveau")
    ap.add_argument("commande", nargs="?", choices=["lancer", "installer", "demarrer"], default="lancer")
    ap.add_argument("--cerveau", help="dossier du dépôt Cerveau")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--sans-navigateur", action="store_true")
    args = ap.parse_args(argv)
    if args.commande == "installer":
        return installer(args.port)
    if args.commande == "demarrer":
        return demarrer(args.port, args.cerveau)
    racine = trouver_cerveau(args.cerveau)
    if not racine or not (racine / "outils" / "cerveau.py").exists():
        print("Cerveau introuvable. Mets le dossier Cerveau à côté de ce dossier, "
              "ou lance : python serveur.py --cerveau C:\\chemin\\vers\\Cerveau")
        return 1
    etat = Etat(Carte(racine))
    pilote_ = pilote.Pilote(etat.diffuser, decrire)
    etat.compteur = pilote.Compteur(etat.diffuser)
    etat.musique = musique.Musique(etat.diffuser)
    etat.alertes = Alertes(racine, etat.diffuser)
    jeton = secrets.token_urlsafe(24)  # seule la page servie ici le connaît : elle seule peut piloter Claude

    def redemarrer():
        """Bouton « Redémarrer » : ferme les sessions, libère le port, relance un serveur neuf, puis quitte."""
        time.sleep(0.3)  # laisse partir la réponse
        pilote_.tout_fermer()
        etat.compteur.arreter()
        etat.musique.arreter()
        etat.alertes.arreter()
        serveur.shutdown()
        serveur.server_close()
        lancer_detache(args.port, racine)
        os._exit(0)

    serveur = ThreadingHTTPServer(("127.0.0.1", args.port),
                                  creer_gestionnaire(etat, args.port, pilote_, jeton, redemarrer))
    serveur.daemon_threads = True
    adresse = f"http://127.0.0.1:{args.port}"
    print(f"Visuel-Cerveau : {adresse}  (Cerveau : {racine})")
    if not hooks_installes(args.port):
        print("Hooks pas encore installés : lance `python serveur.py installer` une fois.")
    print("Ctrl+C pour arrêter.")
    if not args.sans_navigateur:
        threading.Timer(0.8, lambda: webbrowser.open(adresse)).start()
    try:
        serveur.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        pilote_.tout_fermer()
        etat.compteur.arreter()
        etat.musique.arreter()
        etat.alertes.arreter()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
