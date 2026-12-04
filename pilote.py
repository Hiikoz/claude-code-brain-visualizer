"""Parler à Claude depuis le visuel : pilote Claude Code (CLI) en stream-json.

Chaque session du visuel est un processus `claude -p --input-format stream-json --output-format stream-json`.
Le protocole (vérifié sur la CLI 2.1.330, celle que Claude desktop lance lui-même) :
  - entrée : {"type":"user","message":{"role":"user","content":"..."}} ; requêtes de contrôle
    {"type":"control_request","request_id":..,"request":{"subtype":"initialize"|"interrupt"|"mcp_status"|
    "mcp_toggle"|"set_permission_mode"|"set_model"|"apply_flag_settings" {"settings":{"effortLevel":..}},...}}
  - sortie : messages system/assistant/user/result, stream_event (texte au fil de l'eau),
    control_request "can_use_tool" (autorisation) auquel on répond par un control_response
    {"behavior":"allow","updatedInput":..} ou {"behavior":"deny","message":..}.
Les hooks de l'utilisateur tournent aussi dans ces sessions : la carte réagit comme d'habitude.
"""
import base64
import binascii
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path

WINDOWS = os.name == "nt"
PROJETS_CLAUDE = Path.home() / ".claude" / "projects"
MODES = ("default", "acceptEdits", "auto", "plan", "bypassPermissions")
EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultracode")  # ultracode : accepté par --effort
TYPES_IMAGE = ("image/png", "image/jpeg", "image/gif", "image/webp")  # envoyées à Claude comme images
DOSSIER_PJ = Path(tempfile.gettempdir()) / "visuel-cerveau"            # les autres pièces jointes, que Claude lit
CONSIGNE = ("Dans cette session, tous les connecteurs (serveurs MCP) sont désactivés au démarrage. "
            "Si tu as besoin d'un connecteur, demande à l'utilisateur d'activer celui qu'il te faut "
            "(bouton Connecteurs du panneau de discussion) en le nommant, puis attends sa réponse avant de continuer.")


# ---------- Trouver la CLI ----------

ARTEFACT_MAX = 5 * 1024 * 1024  # aperçu des artefacts : fichiers HTML jusqu'à 5 Mo
URL_ARTEFACT = re.compile(r"https://(?:preview\.)?claude\.ai/(?:code/)?artifact/[A-Za-z0-9_-]+")


def _version(p):
    m = re.search(r"claude-code[\\/](\d+)\.(\d+)\.(\d+)", str(p))
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def trouver_claude():
    """CLAUDE_EXE, sinon `claude` dans le PATH, sinon la CLI que Claude desktop installe (la plus récente)."""
    if os.environ.get("CLAUDE_EXE") and Path(os.environ["CLAUDE_EXE"]).exists():
        return os.environ["CLAUDE_EXE"]
    import shutil
    trouve = shutil.which("claude")
    if trouve:
        return trouve
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "Claude-Data"
    if base.exists():
        exes = list(base.glob("*/claude-code/*/*/claude.exe"))
        if exes:
            return str(max(exes, key=lambda p: (_version(p), p.stat().st_mtime)))
    return None


def environnement():
    """Environnement propre : le serveur peut avoir été lancé par un hook d'une session Claude desktop,
    dont les variables (session enfant, jetons, socket de l'app) ne doivent pas passer aux sessions du visuel."""
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith(("CLAUDE", "ANTHROPIC_", "MCP_")) and k != "CLAUDE_CONFIG_DIR")}
    env["CLAUDE_CODE_ENABLE_ASK_USER_QUESTION_TOOL"] = "true"  # les questions à choix s'affichent dans le visuel
    env["CLAUDE_CODE_ARTIFACT"] = "1"  # outil Artifact (coupé par défaut en mode -p), carte dans le fil
    return env


# ---------- Sessions enregistrées par Claude Code (~/.claude/projects) ----------

def _lignes_debut(f, n=60):
    with open(f, encoding="utf-8", errors="replace") as fh:
        for i, l in enumerate(fh):
            if i >= n:
                break
            yield l


def _lignes_fin(f, octets=262144):
    with open(f, "rb") as fh:
        fh.seek(0, 2)
        taille = fh.tell()
        fh.seek(max(0, taille - octets))
        return fh.read().decode("utf-8", "replace").splitlines()[1 if taille > octets else 0:]


def _json(l):
    try:
        return json.loads(l)
    except ValueError:
        return None


def resume_session(f):
    cwd, titre, invite = None, None, None
    for l in _lignes_debut(f):
        d = _json(l)
        if not d:
            continue
        cwd = cwd or d.get("cwd")
        if not invite and d.get("type") == "queue-operation" and isinstance(d.get("content"), str):
            invite = d["content"]
        if not invite and d.get("type") == "user" and isinstance((d.get("message") or {}).get("content"), str):
            invite = d["message"]["content"]
    for l in _lignes_fin(f):
        d = _json(l)
        if not d:
            continue
        if d.get("type") == "custom-title" and d.get("customTitle"):
            titre = d["customTitle"]
        elif d.get("type") == "last-prompt" and d.get("lastPrompt") and not invite:
            invite = d["lastPrompt"]
        cwd = cwd or d.get("cwd")
    return {"id": f.stem, "cwd": cwd or "", "titre": titre or court(invite or "(sans titre)", 80),
            "modifie": int(f.stat().st_mtime * 1000), "taille": f.stat().st_size}


def sessions_disque(limite=40):
    if not PROJETS_CLAUDE.exists():
        return []
    fichiers = sorted(PROJETS_CLAUDE.glob("*/*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    res = []
    for f in fichiers:
        if len(res) >= limite:
            break
        try:
            if f.stat().st_size < 200:
                continue
            res.append(resume_session(f))
        except OSError:
            continue
    return res


def fichier_session(sid):
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", sid or ""):
        return None
    trouves = list(PROJETS_CLAUDE.glob(f"*/{sid}.jsonl"))
    return trouves[0] if trouves else None


def court(texte, n=110):
    texte = " ".join(str(texte).split())
    return texte if len(texte) <= n else texte[: n - 1] + "…"


# ---------- Une session pilotée ----------

class Session:
    def __init__(self, gestion, sid, cwd, modele=None, effort=None, mode="auto", reprise=False, titre=None):
        self.g = gestion
        self.id = sid
        self.cwd = cwd
        self.modele = modele
        self.effort = effort
        self.mode = mode if mode in MODES else "auto"
        self.reprise = reprise
        self.titre = titre or "Nouvelle session"
        self.etat = "demarrage"          # demarrage | pret | travail | attente | arretee
        self.items = deque(maxlen=1500)  # ce que la discussion affiche
        self.index = {}                  # id d'item -> item
        self.connecteurs = []
        self.connecteurs_vus = set()     # coupés au démarrage : ceux que l'utilisateur réactive restent actifs
        self.proc = None
        self.verrou = threading.Lock()   # écriture sur stdin
        self.attentes = {}               # request_id -> rappel(réponse)
        self.textes_flux = set()         # messages dont le texte est arrivé au fil de l'eau
        self.stderr = deque(maxlen=30)
        self.limite_vue = None
        self.interrompu = False
        self.modifie = time.time()

    # --- vue ---

    def info(self):
        return {"id": self.id, "cwd": self.cwd, "titre": self.titre, "etat": self.etat, "mode": self.mode,
                "modele": self.modele or "", "effort": self.effort or "", "connecteurs": self.connecteurs,
                "modifie": int(self.modifie * 1000)}

    def _diffuser(self, **m):
        self.g.diffuser({"genre": "chat", "session": self.id, **m})

    def _etat(self, etat):
        if etat != self.etat:
            self.etat = etat
            self.modifie = time.time()
            self._diffuser(k="session", info=self.info())

    def ajouter(self, item, diffuser=True):
        item.setdefault("id", uuid.uuid4().hex[:12])
        item["t"] = int(time.time() * 1000)
        self.items.append(item)
        self.index[item["id"]] = item
        if len(self.index) > 3000:  # garde l'index aligné sur les items conservés
            garder = {i["id"] for i in self.items}
            self.index = {k: v for k, v in self.index.items() if k in garder}
        if diffuser:
            self._diffuser(k="item", item=item)
        return item

    def maj(self, iid, **champs):
        item = self.index.get(iid)
        if item:
            item.update(champs)
            self._diffuser(k="maj", id=iid, champs=champs)

    # --- processus ---

    def demarrer(self):
        exe = trouver_claude()
        if not exe:
            self.ajouter({"k": "erreur", "texte": "Claude Code introuvable (ni CLAUDE_EXE, ni `claude` dans le PATH, "
                                                   "ni la CLI de Claude desktop)."})
            self._etat("arretee")
            return
        args = [exe, "-p", "--output-format", "stream-json", "--input-format", "stream-json", "--verbose",
                "--include-partial-messages", "--permission-prompt-tool", "stdio",
                "--permission-mode", self.mode, "--append-system-prompt", CONSIGNE]
        args += ["--resume", self.id] if self.reprise else ["--session-id", self.id]
        if self.modele:
            args += ["--model", self.modele]
        if self.effort in EFFORTS:
            args += ["--effort", self.effort]
        options = {"creationflags": 0x08000000} if WINDOWS else {"start_new_session": True}
        try:
            self.proc = subprocess.Popen(args, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, env=environnement(), **options)
        except OSError as e:
            self.ajouter({"k": "erreur", "texte": f"Lancement impossible : {e}"})
            self._etat("arretee")
            return
        self.textes_flux = set()
        self.connecteurs_vus = set()
        threading.Thread(target=self._lire, daemon=True).start()
        threading.Thread(target=self._lire_erreurs, daemon=True).start()
        self.requete({"subtype": "initialize"}, lambda r: self._etat("pret") if self.etat == "demarrage" else None)
        self.rafraichir_connecteurs()
        proc = self.proc  # les connecteurs se connectent en arrière-plan : on relit leur état un peu plus tard
        for delai in (2, 5, 10, 20, 40):
            minuteur = threading.Timer(delai, lambda: proc is self.proc and self.vivant() and self.rafraichir_connecteurs())
            minuteur.daemon = True
            minuteur.start()

    def vivant(self):
        return self.proc is not None and self.proc.poll() is None

    def ecrire(self, obj):
        if not self.vivant():
            return False
        try:
            with self.verrou:
                self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            return True
        except OSError:
            return False

    def requete(self, demande, rappel=None):
        rid = "v-" + uuid.uuid4().hex[:10]
        if rappel:
            self.attentes[rid] = rappel
        self.ecrire({"type": "control_request", "request_id": rid, "request": demande})
        return rid

    def fermer(self):
        if self.vivant():
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self._etat("arretee")

    # --- actions venues du visuel ---

    def _pieces_jointes(self, fichiers):
        """Images -> blocs image ; autres fichiers -> enregistrés sur le disque, chemin donné à Claude."""
        blocs, images, autres, chemins = [], [], [], []
        for f in fichiers or []:
            nom = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(f.get("nom") or "fichier")).strip(" .") or "fichier"
            try:
                donnees = base64.b64decode(str(f.get("data") or ""), validate=True)
            except (binascii.Error, ValueError):
                raise ValueError(f"Pièce jointe illisible : {nom}")
            type_ = str(f.get("type") or "")
            if type_ in TYPES_IMAGE:
                blocs.append({"type": "image", "source": {"type": "base64", "media_type": type_,
                                                          "data": base64.b64encode(donnees).decode("ascii")}})
                images.append(self.g.garder_image(type_, donnees))
            else:
                dossier = DOSSIER_PJ / self.id
                dossier.mkdir(parents=True, exist_ok=True)
                cible, n = dossier / nom, 1
                while cible.exists():
                    cible, n = dossier / f"{Path(nom).stem} ({n}){Path(nom).suffix}", n + 1
                cible.write_bytes(donnees)
                chemins.append(str(cible))
                autres.append(nom)
        return blocs, images, autres, chemins

    def envoyer(self, texte, fichiers=None):
        blocs, images, autres, chemins = self._pieces_jointes(fichiers)
        if not self.vivant():  # session arrêtée : on la relance en reprise, même identifiant
            self.reprise = fichier_session(self.id) is not None
            self.demarrer()
        if self.titre == "Nouvelle session":
            self.titre = court(texte or ", ".join(autres) or "Image", 70)
        en_attente = [i for i in self.items if i.get("k") == "demande" and i.get("etat") == "attente"]
        if en_attente and texte and not chemins:
            # Claude attend une autorisation ou une réponse : le message (dicté ou tapé) y répond,
            # sinon il resterait bloqué derrière la demande.
            self.ajouter({"k": "moi", "texte": texte, "images": images, "fichiers": autres})
            for item in en_attente:
                self.ecrire({"type": "control_response", "response": {
                    "subtype": "success", "request_id": item["id"], "response": {
                        "behavior": "deny", "message": "L'utilisateur a répondu depuis le visuel : " + texte}}})
                self.maj(item["id"], etat="refusee")
            self._etat("travail")
            return True
        self.ajouter({"k": "moi", "texte": texte, "images": images, "fichiers": autres})
        message = texte
        if chemins:
            message += ("\n\n" if message else "") + "Pièces jointes (à lire avec Read) :\n" + \
                "\n".join(f"- {c}" for c in chemins)
        contenu = ([{"type": "text", "text": message}] if message else []) + blocs if blocs else message
        ok = self.ecrire({"type": "user", "message": {"role": "user", "content": contenu},
                          "parent_tool_use_id": None, "session_id": ""})
        if ok:
            self._etat("travail")
        else:
            self.ajouter({"k": "erreur", "texte": "Message non transmis : la session ne répond pas."})
        return ok

    def interrompre(self):
        self.interrompu = True
        self.requete({"subtype": "interrupt"})

    def repondre(self, rid, decision, reponses=None):
        item = self.index.get(rid)
        if not item or item.get("k") != "demande" or item.get("etat") != "attente":
            return False
        entree = item.get("entree") or {}
        if decision == "refuser":
            corps = {"behavior": "deny", "message": "L'utilisateur a refusé depuis le visuel."}
        else:
            corps = {"behavior": "allow", "updatedInput": entree}
            if reponses and item.get("questions"):
                corps["updatedInput"] = {**entree, "answers": reponses}
            if decision == "toujours" and item.get("suggestions"):
                corps["updatedPermissions"] = item["suggestions"]
        self.ecrire({"type": "control_response",
                     "response": {"subtype": "success", "request_id": rid, "response": corps}})
        self.maj(rid, etat={"refuser": "refusee"}.get(decision, "acceptee"), reponses=reponses or None)
        if not any(i.get("k") == "demande" and i.get("etat") == "attente" for i in self.items):
            self._etat("travail")
        return True

    def changer_mode(self, mode):
        if mode not in MODES:
            return False
        def fait(r):
            self.mode = mode
            self._diffuser(k="session", info=self.info())
        self.requete({"subtype": "set_permission_mode", "mode": mode}, fait)
        return True

    def changer_modele(self, modele):
        def fait(r):
            self.modele = modele or None
            self._diffuser(k="session", info=self.info())
        self.requete({"subtype": "set_model", "model": modele or "default"}, fait)
        return True

    def changer_effort(self, effort):
        """En cours de session : requête apply_flag_settings {effortLevel} (null = effort par défaut)."""
        effort = effort or None
        if effort is not None and effort not in EFFORTS:
            return False
        if not self.vivant():  # session arrêtée : l'effort servira à la relance (--effort)
            self.effort = effort
            self._diffuser(k="session", info=self.info())
            return True
        def fait(r):
            self.effort = effort
            self._diffuser(k="session", info=self.info())
        reglages = {"effortLevel": effort}
        if effort == "ultracode":  # comme --effort ultracode : xhigh + orchestration
            reglages = {"effortLevel": "xhigh", "ultracode": True}
        elif self.effort == "ultracode":
            reglages["ultracode"] = False
        self.requete({"subtype": "apply_flag_settings", "settings": reglages}, fait)
        return True

    def basculer_connecteur(self, nom, actif):
        self.requete({"subtype": "mcp_toggle", "serverName": nom, "enabled": bool(actif)},
                     lambda r: self.rafraichir_connecteurs())

    def rafraichir_connecteurs(self):
        def recu(r):
            liste = (r or {}).get("mcpServers") or []
            self.connecteurs = [{"nom": s.get("name"), "statut": s.get("status"),
                                 "outils": len(s.get("tools") or [])} for s in liste]
            self._diffuser(k="session", info=self.info())
            for c in self.connecteurs:  # coupe chaque connecteur la première fois qu'il apparaît
                if c["nom"] and c["nom"] not in self.connecteurs_vus:
                    self.connecteurs_vus.add(c["nom"])
                    if c["statut"] != "disabled":
                        self.basculer_connecteur(c["nom"], False)
        self.requete({"subtype": "mcp_status"}, recu)

    # --- lecture de la sortie de la CLI ---

    def _lire_erreurs(self):
        for l in self.proc.stderr:
            self.stderr.append(l.decode("utf-8", "replace").rstrip())

    def _lire(self):
        proc = self.proc
        for l in proc.stdout:
            d = _json(l.decode("utf-8", "replace"))
            if not isinstance(d, dict):
                continue
            try:
                self._traiter(d)
            except Exception as e:  # un message inattendu ne doit pas couper la session
                self.stderr.append(f"visuel : {e!r}")
        code = proc.wait()
        if proc is self.proc:
            for item in self.items:
                if item.get("k") == "demande" and item.get("etat") == "attente":
                    self.maj(item["id"], etat="annulee")
            if code not in (0, None) and self.etat != "arretee":
                detail = " · ".join(x for x in list(self.stderr)[-3:] if x)
                self.ajouter({"k": "erreur", "texte": f"Claude Code s'est arrêté (code {code}). {court(detail, 400)}"})
            self._etat("arretee")

    def _traiter(self, d):
        t = d.get("type")
        if t == "control_response":
            r = d.get("response") or {}
            rappel = self.attentes.pop(r.get("request_id"), None)
            if r.get("subtype") == "error":
                if r.get("request_id", "").startswith("v-"):
                    self.ajouter({"k": "info", "texte": f"Refusé par Claude Code : {court(r.get('error'), 200)}"})
            elif rappel:
                rappel(r.get("response"))
            return
        if t == "control_request":
            self._demande(d.get("request_id"), d.get("request") or {})
            return
        if t == "control_cancel_request":
            self.maj(d.get("request_id"), etat="annulee")
            return
        if d.get("parent_tool_use_id"):  # travail d'un sous-agent : la carte le montre, la discussion non
            return
        if t == "stream_event":
            self._flux(d.get("event") or {}, d)
        elif t == "assistant":
            self._assistant(d.get("message") or {})
        elif t == "user":
            self._resultats(d.get("message") or {})
        elif t == "system":
            st = d.get("subtype")
            if st == "init":
                self.modele = d.get("model") or self.modele
                if self.etat == "demarrage":
                    self._etat("pret")
                self._diffuser(k="session", info=self.info())
            elif st == "status" and d.get("status") == "requesting" and self.etat in ("pret", "demarrage"):
                self._etat("travail")
            elif st == "compact_boundary":
                self.ajouter({"k": "info", "texte": "Conversation résumée pour libérer de la place."})
            elif st == "api_retry":
                self.ajouter({"k": "info", "texte": "Nouvel essai de connexion à l'API…"})
        elif t == "rate_limit_event":
            info = d.get("rate_limit_info") or {}
            if info.get("status") not in (None, "allowed"):
                fen = (info.get("unifiedWindows") or {}).get(info.get("rateLimitType") or "", {})
                pct = round(100 * (fen.get("utilization") or info.get("utilization") or 0))
                cle = (info.get("status"), info.get("rateLimitType"))
                if cle != self.limite_vue:
                    self.limite_vue = cle
                    nom = {"seven_day": "7 jours", "five_hour": "5 heures"}.get(info.get("rateLimitType"), "")
                    self.ajouter({"k": "info", "texte": f"Limite d'utilisation {nom} : {pct} % utilisés."
                                  if info.get("status") == "allowed_warning" else "Limite d'utilisation atteinte."})
        elif t == "result":
            texte = None
            if self.interrompu:
                texte, self.interrompu = "Interrompu.", False
            elif d.get("subtype") != "success" or d.get("is_error"):
                texte = d.get("result") or " ".join(map(str, d.get("errors") or [])) or d.get("subtype")
            self.ajouter({"k": "fin", "duree": d.get("duration_ms"), "erreur": texte})
            self._etat("pret")

    def _flux(self, ev, d):
        typ = ev.get("type")
        mid = d.get("api_message_id") or ""
        if typ == "content_block_start":
            bloc = ev.get("content_block") or {}
            if bloc.get("type") == "text":
                self.textes_flux.add(mid)
                self.ajouter({"id": f"{mid}:{ev.get('index')}", "k": "texte", "texte": bloc.get("text") or ""})
            elif bloc.get("type") in ("thinking", "redacted_thinking"):
                self._diffuser(k="pense")
        elif typ == "content_block_delta":
            delta = ev.get("delta") or {}
            if delta.get("type") == "text_delta":
                iid = f"{mid}:{ev.get('index')}"
                item = self.index.get(iid)
                if item is not None:
                    item["texte"] += delta.get("text") or ""
                    self._diffuser(k="ajout", id=iid, texte=delta.get("text") or "")

    def _assistant(self, m):
        for bloc in m.get("content") or []:
            if bloc.get("type") == "text" and m.get("id") not in self.textes_flux and bloc.get("text"):
                self.ajouter({"k": "texte", "texte": bloc["text"]})
            elif bloc.get("type") == "tool_use" and bloc.get("id") not in self.index \
                    and bloc.get("name") not in ("AskUserQuestion", "ExitPlanMode"):  # déjà montrés en carte
                icone, verbe, cible, detail = self.g.decrire(bloc.get("name") or "", bloc.get("input") or {})
                if verbe in ("Lit", "Écrit", "Modifie") and cible:
                    cible = cible.replace("\\", "/").split("/")[-1]
                self.ajouter({"id": bloc["id"], "k": "outil", "outil": bloc.get("name"), "icone": icone,
                              "verbe": verbe, "cible": cible, "detail": detail})
                if bloc.get("name") == "Artifact":
                    self._artefact(bloc["id"], bloc.get("input") or {})

    def _artefact(self, tid, ti):
        """Carte d'un artefact publié : titre, lien claude.ai (à la réponse) et aperçu du fichier HTML local.
        claude.ai refuse d'être affiché dans un cadre (frame-ancestors) : l'aperçu est le fichier publié."""
        if (ti.get("action") or "publish") != "publish" or ti.get("asset") or not ti.get("file_path"):
            return
        f = Path(str(ti["file_path"]))
        if not f.is_absolute():
            f = Path(self.cwd) / f
        page = None
        try:
            if f.suffix.lower() in (".html", ".htm") and f.stat().st_size <= ARTEFACT_MAX:
                page = self.g.garder_image("text/html; charset=utf-8", f.read_bytes())
        except OSError:
            pass
        self.ajouter({"id": f"{tid}:artefact", "k": "artefact", "titre": ti.get("title") or ti.get("label") or f.stem,
                      "fichier": f.name, "page": page, "url": ti.get("url") or None, "etat": "publication"})

    def _resultats(self, m):
        contenu = m.get("content")
        if not isinstance(contenu, list):
            return
        for bloc in contenu:
            if isinstance(bloc, dict) and bloc.get("type") == "tool_result"                     and f"{bloc.get('tool_use_id')}:artefact" in self.index:
                res = bloc.get("content")
                if isinstance(res, list):
                    res = " ".join(x.get("text", "") for x in res if isinstance(x, dict))
                url = URL_ARTEFACT.search(str(res or ""))
                champs = {"etat": "erreur" if bloc.get("is_error") else "publie"}
                if url and not bloc.get("is_error"):
                    champs["url"] = url.group(0)
                self.maj(f"{bloc.get('tool_use_id')}:artefact", **champs)
            if isinstance(bloc, dict) and bloc.get("type") == "tool_result" and isinstance(bloc.get("content"), list):
                images = []
                for x in bloc["content"]:  # captures d'écran et images lues par Claude
                    src = (x.get("source") or {}) if isinstance(x, dict) and x.get("type") == "image" else {}
                    if src.get("type") == "base64" and src.get("data"):
                        try:
                            images.append(self.g.garder_image(src.get("media_type") or "image/png",
                                                              base64.b64decode(src["data"])))
                        except (binascii.Error, ValueError):
                            pass
                if images:
                    self.ajouter({"k": "image", "images": images})
            if isinstance(bloc, dict) and bloc.get("type") == "tool_result" and bloc.get("is_error"):
                res = bloc.get("content")
                if isinstance(res, list):
                    res = " ".join(x.get("text", "") for x in res if isinstance(x, dict))
                self.maj(bloc.get("tool_use_id"), erreur=court(res or "erreur", 300))

    def _demande(self, rid, r):
        if r.get("subtype") != "can_use_tool":  # requête inconnue : on répond par une erreur, sans bloquer
            self.ecrire({"type": "control_response", "response": {"subtype": "error", "request_id": rid,
                                                                  "error": "non géré par le visuel"}})
            return
        outil = r.get("tool_name") or ""
        entree = r.get("input") or {}
        icone, verbe, cible, detail = self.g.decrire(outil, entree)
        if verbe in ("Lit", "Écrit", "Modifie") and cible:
            cible = cible.replace("\\", "/").split("/")[-1]
        item = {"id": rid, "k": "demande", "etat": "attente", "outil": outil, "icone": icone,
                "titre": f"{verbe} {cible}".strip(), "detail": detail, "entree": entree,
                "raison": r.get("decision_reason") or "", "suggestions": r.get("permission_suggestions") or []}
        if outil == "AskUserQuestion":
            item["questions"] = entree.get("questions") or []
            item["titre"] = "Claude te pose une question"
        elif outil == "ExitPlanMode":
            item["plan"] = entree.get("plan") or ""
            item["titre"] = "Claude propose un plan"
        elif outil in ("Edit", "Write", "MultiEdit"):
            item["detail"] = court(entree.get("new_string") or entree.get("content") or "", 600)
            item["chemin"] = entree.get("file_path") or ""
        self.ajouter(item)
        self._etat("attente")


# ---------- Toutes les sessions du visuel ----------

class Pilote:
    def __init__(self, diffuser, decrire):
        self.diffuser = diffuser
        self.decrire = decrire
        self.sessions = {}
        self.verrou = threading.Lock()
        self.images = OrderedDict()  # id -> (type, octets) : pièces jointes et captures affichées dans le fil

    def garder_image(self, type_, donnees):
        iid = uuid.uuid4().hex[:16]
        with self.verrou:
            self.images[iid] = (type_, donnees)
            while len(self.images) > 300:
                self.images.popitem(last=False)
        return iid

    def image(self, iid):
        return self.images.get(iid)

    def etat(self):
        with self.verrou:
            liste = sorted(self.sessions.values(), key=lambda s: s.modifie, reverse=True)
        return {"claude": bool(trouver_claude()), "modes": MODES, "efforts": EFFORTS,
                "sessions": [{**s.info(), "items": list(s.items)} for s in liste]}

    def session(self, sid):
        return self.sessions.get(sid)

    def nouvelle(self, cwd, modele=None, effort=None, mode="auto"):
        if not cwd or not Path(cwd).is_dir():
            raise ValueError(f"Dossier introuvable : {cwd}")
        s = Session(self, str(uuid.uuid4()), str(Path(cwd).resolve()), modele or None, effort or None, mode)
        with self.verrou:
            self.sessions[s.id] = s
        self.diffuser({"genre": "chat", "session": s.id, "k": "session", "info": s.info(), "nouvelle": True})
        s.demarrer()
        return s

    def reprendre(self, sid, mode="auto"):
        if sid in self.sessions:
            s = self.sessions[sid]
            if not s.vivant():
                s.reprise = True
                s.demarrer()
            return s
        f = fichier_session(sid)
        if not f:
            raise ValueError("Session introuvable sur ce PC.")
        r = resume_session(f)
        if not r["cwd"] or not Path(r["cwd"]).is_dir():
            raise ValueError(f"Le dossier de cette session n'existe plus : {r['cwd']}")
        s = Session(self, sid, r["cwd"], mode=mode, reprise=True, titre=r["titre"])
        for item in historique(f):
            s.ajouter(item, diffuser=False)
        s.ajouter({"k": "info", "texte": "Session reprise ici. Si elle est encore ouverte dans Claude desktop, "
                                         "n'écris que d'un seul côté."}, diffuser=False)
        with self.verrou:
            self.sessions[sid] = s
        self.diffuser({"genre": "chat", "session": s.id, "k": "session", "info": s.info(), "nouvelle": True,
                       "items": list(s.items)})
        s.demarrer()
        return s

    def supprimer(self, sid):
        """Supprime une ancienne session du disque (fichier .jsonl et son dossier annexe)."""
        if sid in self.sessions:
            raise ValueError("Cette session est ouverte dans le visuel : arrête-la d'abord.")
        f = fichier_session(sid)
        if not f:
            raise ValueError("Session introuvable sur ce PC.")
        if time.time() - f.stat().st_mtime < 120:
            raise ValueError("Session utilisée il y a moins de 2 minutes (peut-être en cours ailleurs).")
        annexe = f.with_suffix("")
        f.unlink()
        if annexe.is_dir():
            shutil.rmtree(annexe, ignore_errors=True)

    def fermer(self, sid, oublier=False):
        s = self.sessions.get(sid)
        if not s:
            return
        s.fermer()
        if oublier:
            with self.verrou:
                self.sessions.pop(sid, None)
            self.diffuser({"genre": "chat", "session": sid, "k": "oubliee"})

    def tout_fermer(self):
        for s in list(self.sessions.values()):
            try:
                s.fermer()
            except Exception:
                pass


# ---------- Consommation du forfait ----------

class Compteur:
    """Consommation du forfait (fenêtres de 5 h et de 7 jours), lue par la requête de contrôle `get_usage`
    (`skip_behaviors` : limites seules) d'une CLI ouverte sans session : aucun message, aucun hook, aucun MCP,
    rien d'enregistré. Relue toutes les minutes et après chaque événement des hooks (10 s d'écart minimum)."""
    PERIODE, ECART = 60, 10

    def __init__(self, diffuser):
        self.diffuser = diffuser
        self.dernier = None
        self.proc = None
        self.fini = False
        self.reveil = threading.Event()
        self.derniere_lecture = 0
        threading.Thread(target=self._boucle, daemon=True).start()

    def rafraichir(self):
        self.reveil.set()

    def arreter(self):
        self.fini = True
        if self.proc and self.proc.poll() is None:
            self.proc.kill()

    def _lancer(self):
        exe = trouver_claude()
        if not exe:
            return False
        args = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                "--strict-mcp-config", "--no-session-persistence", "--settings", '{"disableAllHooks": true}']
        options = {"creationflags": 0x08000000} if WINDOWS else {"start_new_session": True}
        self.proc = subprocess.Popen(args, cwd=tempfile.gettempdir(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=environnement(), **options)
        threading.Thread(target=self._lire, args=(self.proc,), daemon=True).start()
        self._ecrire({"subtype": "initialize"})
        return True

    def _ecrire(self, demande):
        self.proc.stdin.write((json.dumps({"type": "control_request", "request_id": "u-" + uuid.uuid4().hex[:8],
                                           "request": demande}) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def _boucle(self):
        while not self.fini:
            attente = self.derniere_lecture + self.ECART - time.time()
            if attente > 0:
                time.sleep(attente)
            self.derniere_lecture = time.time()
            try:
                if (self.proc and self.proc.poll() is None) or self._lancer():
                    self._ecrire({"subtype": "get_usage", "skip_behaviors": True})
            except OSError:
                self.proc = None
            self.reveil.wait(self.PERIODE)
            self.reveil.clear()

    def _lire(self, proc):
        for l in proc.stdout:
            d = _json(l.decode("utf-8", "replace"))
            r = (d or {}).get("response") or {} if isinstance(d, dict) and d.get("type") == "control_response" else {}
            limites = (r.get("response") or {}).get("rate_limits") if r.get("subtype") == "success" else None
            if not isinstance(limites, dict):
                continue
            def fenetre(cle):
                f = limites.get(cle) or {}
                return {"pct": f["utilization"], "fin": f.get("resets_at")} \
                    if isinstance(f.get("utilization"), (int, float)) else None
            conso = {"session": fenetre("five_hour"), "semaine": fenetre("seven_day")}
            if conso != self.dernier:
                self.dernier = conso
                self.diffuser({"genre": "conso", "conso": conso})


def historique(f, limite=150):
    """Derniers échanges d'une session enregistrée, pour l'afficher quand on la reprend."""
    items, vus = [], set()
    with open(f, encoding="utf-8", errors="replace") as fh:
        for l in fh:
            d = _json(l)
            if not isinstance(d, dict) or d.get("isSidechain") or d.get("type") not in ("user", "assistant"):
                continue
            m = d.get("message") or {}
            contenu = m.get("content")
            if d["type"] == "user":
                if d.get("isMeta") or (d.get("origin") or {}).get("kind") not in (None, "human"):
                    continue
                if isinstance(contenu, str):
                    texte = contenu
                elif isinstance(contenu, list):
                    texte = "\n".join(b.get("text", "") for b in contenu
                                      if isinstance(b, dict) and b.get("type") == "text")
                else:
                    texte = ""
                texte = texte.strip()
                if texte and not texte.startswith(("<", "[Request interrupted")):
                    items.append({"k": "moi", "texte": texte})
            else:
                for b in contenu or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and b.get("text", "").strip() \
                            and b["text"].strip() != "No response requested.":  # message ajouté après une interruption
                        cle = (m.get("id"), b["text"][:50])
                        if cle not in vus:
                            vus.add(cle)
                            items.append({"k": "texte", "texte": b["text"]})
    items = items[-limite:]
    if items:
        items.insert(0, {"k": "info", "texte": "Historique de la session (textes seulement)."})
    return items
