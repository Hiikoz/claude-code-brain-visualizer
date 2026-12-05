# Visuel-Cerveau (claude-code-brain-visualizer)

*A local 3D view of your Claude Code project memory, with Claude's live path (files read, searches, commands, edits), a chat panel, usage gauges and a project dashboard. Windows, Python, no dependencies. French docs.*

Un site local qui affiche ton **Cerveau** ([claude-code-brain](https://github.com/Hiikoz/claude-code-brain), la mémoire de tes projets pour Claude Code) en 3D et,
en direct, le chemin de Claude : chaque fichier lu, chaque recherche, chaque commande, chaque
modification. Tu peux aussi parler à Claude depuis la page, suivre ta consommation et ouvrir le
tableau de bord de tes projets.

Tout reste sur ton PC : le serveur n'écoute que sur `127.0.0.1`. Pensé pour **Windows**.

![Thème Galaxie : le Cerveau au centre, les projets en constellations, le chemin de Claude en or](docs/images/theme-galaxie.png)

*Images faites avec des projets fictifs.*

## Installation (5 minutes)

Il faut : [Python 3](https://www.python.org/downloads/) (cocher « Add python.exe to PATH »),
[Git](https://git-scm.com) et [Claude Code](https://claude.com/claude-code), connecté une fois
(`claude auth login`).

1. **Installe le Cerveau** d'abord ([claude-code-brain](https://github.com/Hiikoz/claude-code-brain)), puis clone ce
   dépôt **à côté**, dans un dossier nommé `Visuel-Cerveau` :

   ```
   Documents\
     Cerveau\
     Visuel-Cerveau\
   ```

   ```bash
   cd Documents
   git clone https://github.com/Hiikoz/claude-code-brain-visualizer Visuel-Cerveau
   cd Visuel-Cerveau
   ```

2. **Branche Claude Code sur le visuel** (une seule fois) :

   ```bash
   python serveur.py installer
   ```

   Cela ajoute des hooks dans `%USERPROFILE%\.claude\settings.json` (une copie de sécurité est faite
   à côté : `settings.avant-visuel-cerveau.json`).

3. **Lance-le** : double-clic sur `lancer.bat` (ou `python serveur.py`). La page s'ouvre sur
   http://127.0.0.1:4777. Ensuite, le serveur démarre tout seul à chaque nouvelle session Claude Code.

4. *(Optionnel)* **En app**, sans barre de navigateur : `python app.pyw raccourci` crée un raccourci
   « Visuel-Cerveau » sur le Bureau et dans le menu Démarrer.

Ton Cerveau est ailleurs ? `python serveur.py --cerveau C:\chemin\vers\Cerveau`.

## Ce que tu as à l'écran

- **Carte 3D** : le Cerveau au centre, tes projets et leurs fichiers autour. Glisser : tourner ;
  clic droit ou Maj + glisser : déplacer ; molette : zoom.
- **Chemin de Claude** : le trajet de la question en cours, numéroté, avec une couleur par action
  (lit, cherche, modifie, crée, lance, web).
- **Alertes** : l'étoile d'un projet qui a un souci (non commité, non poussé, fiche en retard…) clignote.
- **Discussion** (bouton Claude) : nouvelle session ou reprise, autorisations, questions, pièces jointes,
  images. Les connecteurs sont coupés au démarrage ; Claude demande celui qu'il lui faut.
- **Tableau de bord** (barre du bas) : chiffres clés, une carte par projet (âge du dernier commit,
  alertes, journal, points ouverts, améliorations, **tokens économisés**), filtres et recherche. Fenêtre déplaçable par son
  en-tête, étirable par le coin bas droit, réductible.
- **Jauges** (en bas à gauche) : consommation du forfait Claude (5 h et semaine).
- **Paramètres** (roue) : 4 thèmes (Galaxie, État cérébral, Futuriste, Abysses), couleurs, tailles,
  éléments affichés, caméra. Les panneaux se déplacent en glissant une zone vide.
- **Mini-lecteur** (contrôles média de Windows, par exemple Apple Music), s'il y a une lecture en cours.
- **Voix** (panneau du haut) : dicter à Claude avec le mot d'éveil « Claude » (reconnaissance vocale d'Edge),
  et entendre le récap de ses réponses grâce à **Jarvis** (voir plus bas).

### Tableau de bord

![Tableau de bord : chiffres clés et une carte par projet](docs/images/tableau-de-bord.png)

**Tokens économisés (estimation théorique)** : sans carte, une tâche commence par explorer le dépôt
(arborescence à 12 tokens par fichier, README, puis 5 fichiers de code de taille médiane lus pour trouver
le bon). Avec le Cerveau, Claude lit la fiche du projet puis va droit au bon fichier. Gain par tâche =
exploration évitée moins la fiche ; nombre de tâches = lignes datées du journal du projet ; 1 token ≈ 4 octets.
C'est un ordre de grandeur, pas une mesure : survoler le chiffre affiche le détail.

### Thèmes

| Galaxie | État cérébral |
|---|---|
| ![Galaxie](docs/images/theme-galaxie.png) | ![État cérébral](docs/images/theme-etat-cerebral.png) |
| **Futuriste** | **Abysses** |
| ![Futuriste](docs/images/theme-futuriste.png) | ![Abysses](docs/images/theme-abysses.png) |

### Paramètres

![Paramètres : thème, ambiances, couleurs, tailles, mouvement](docs/images/parametres.png)

## Jarvis : Claude te parle (optionnel)

Le dossier `jarvis/` fait lire à voix haute le récap de chaque réponse de Claude (voix neurale gratuite
de Microsoft Edge). Il ne parle que quand le micro du visuel est allumé.

1. Installe la voix : `python -m pip install --user edge-tts` (internet requis pour parler).
2. Teste : `python jarvis/jarvis.py dis "Bonjour, je suis prêt."`
3. Branche-le sur Claude Code : `python jarvis/jarvis.py installer` (hook `Stop` dans
   `%USERPROFILE%\.claude\settings.json` ; `desinstaller` le retire).
4. Pour qu'il lise un récap court plutôt que tout le message, ajoute à `%USERPROFILE%\.claude\CLAUDE.md` :

   ```markdown
   ## Voix
   - Terminer le message final par une ligne `Voix : ...` : une ou deux phrases simples qui résument
     la réponse, sans chemin, code ni tableau. Seule cette ligne est lue à voix haute.
   ```

Réglages (voix, vitesse, hauteur, volume) : bouton roue du panneau Voix. Ils sont gardés dans
`jarvis/config.json` (hors Git). Le texte lu est envoyé au service de synthèse d'Edge (Microsoft) :
n'active pas la voix si tes réponses contiennent des informations que tu ne veux pas faire sortir de ton PC.

## Bon à savoir

- Le visuel montre les **actions** de Claude, pas ses réflexions.
- Si le serveur ne tourne pas, Claude Code fonctionne normalement (le hook échoue sans bloquer).
- Seule la page servie par le serveur peut piloter Claude (jeton tiré au démarrage, contrôle de
  `Host` et `Origin`).
- **Désinstaller** : retirer de `settings.json` les entrées qui contiennent `127.0.0.1:4777`
  (ou remettre la copie de sécurité).

## Fichiers

| Fichier | Rôle |
|---|---|
| `serveur.py` | Serveur (Python sans dépendance) : carte, hooks, installation, tableau de bord. Réutilise `outils/cerveau.py` du Cerveau. |
| `pilote.py` | Sessions Claude Code pilotées depuis la page. |
| `musique.py`, `musique.ps1` | Mini-lecteur (contrôles média de Windows). |
| `page/index.html` | La page (carte, discussion, panneaux). |
| `app.pyw`, `icone.ico` | Ouverture en app et raccourcis. |
| `lancer.bat` | Lancement par double-clic. |
| `jarvis/` | Lecture à voix haute des réponses (optionnel). |
| `tests.py` | Tests des protections : `python tests.py`. |
