# Jarvis

Claude Code parle à voix haute sur le PC (voix neurale gratuite de Microsoft Edge, `fr-FR-HenriNeural`) :

- à la fin de chaque réponse, il lit son récap, et rien d'autre.

Réglages et micro (mot d'éveil « Claude ») : petit panneau « Voix » de Visuel-Cerveau.

## Installation

1. `python -m pip install --user edge-tts` (internet requis pour parler ; service non officiel d'Edge).
2. `python jarvis.py dis "Bonjour, je suis prêt."` pour tester la voix.
3. `python jarvis.py installer` : ajoute le hook `Stop` dans
   `%USERPROFILE%\.claude\settings.json` (copie : `settings.avant-jarvis.json`).
   `python jarvis.py desinstaller` les retire.

Le récap court vient d'une consigne dans `%USERPROFILE%\.claude\CLAUDE.md`.

## Réglages (`config.json`)

Fichier hors Git, écrit par le visuel ; créé depuis `config.exemple.json` s'il manque.

- `active` : lecture du récap (true / false).
- `voix` : nom d'une voix Edge (`python -m edge_tts --list-voices`).
- `vitesse` (ex. `+10%`), `hauteur` (ex. `-4Hz`), `volume` (0 à 100).
- `max_caracteres` : longueur maximale lue.

Erreurs : `etat/erreurs.log`.
