#!/usr/bin/env python3
"""Tests des protections du serveur : jeton (X-Jeton) et contrôle Host / Origin.

    python tests.py

Lance un serveur de test sur un port libre, avec un faux pilote (aucune session Claude n'est créée).
"""
import http.client
import json
import socket
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import serveur


class FauxPilote:
    sessions = {}

    def etat(self):
        return {"sessions": []}

    def session(self, _id):
        return None

    def image(self, _id):
        return None


def port_libre():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Protections(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.port = port_libre()
        cls.jeton = "jeton-de-test"
        cls.redemarrages = []
        etat = SimpleNamespace(carte=SimpleNamespace(racine=Path(".")), alertes=None, musique=None, compteur=None,
                               evenements=[], recevoir=lambda h: None)
        gest = serveur.creer_gestionnaire(etat, cls.port, FauxPilote(), cls.jeton,
                                          redemarrer=lambda: cls.redemarrages.append(1))
        cls.srv = ThreadingHTTPServer(("127.0.0.1", cls.port), gest)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def requete(self, methode, chemin, jeton=None, hote=None, origine=None, corps=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        entetes = {"Host": hote or f"127.0.0.1:{self.port}"}
        if jeton:
            entetes["X-Jeton"] = jeton
        if origine:
            entetes["Origin"] = origine
        donnees = json.dumps(corps).encode() if corps is not None else None
        if donnees is not None:
            entetes["Content-Type"] = "application/json"
        c.request(methode, chemin, body=donnees, headers=entetes)
        r = c.getresponse()
        contenu = r.read()
        c.close()
        return r.status, contenu

    # --- jeton ---

    def test_routes_protegees_sans_jeton(self):
        for methode, chemin in [("GET", "/chat/etat"), ("GET", "/chat/sessions"), ("GET", "/chat/dossiers"),
                                ("GET", "/jarvis/config"), ("GET", "/tableau"), ("POST", "/chat/envoyer"),
                                ("POST", "/chat/nouvelle"), ("POST", "/chat/redemarrer"), ("POST", "/jarvis/config"),
                                ("POST", "/musique/commande")]:
            with self.subTest(chemin=chemin):
                self.assertEqual(self.requete(methode, chemin, corps={} if methode == "POST" else None)[0], 403)
        self.assertEqual(self.redemarrages, [])

    def test_mauvais_jeton(self):
        self.assertEqual(self.requete("GET", "/chat/etat", jeton="faux")[0], 403)
        self.assertEqual(self.requete("POST", "/chat/envoyer", jeton="faux", corps={})[0], 403)

    def test_bon_jeton(self):
        statut, corps = self.requete("GET", "/chat/etat", jeton=self.jeton)
        self.assertEqual(statut, 200)
        self.assertEqual(json.loads(corps), {"sessions": []})
        self.assertEqual(self.requete("GET", "/chat/etat", jeton=self.jeton, hote=f"localhost:{self.port}")[0], 200)

    def test_action_inconnue_et_session_inconnue(self):
        self.assertEqual(self.requete("POST", "/chat/rm-rf", jeton=self.jeton, corps={})[0], 404)
        statut, corps = self.requete("POST", "/chat/envoyer", jeton=self.jeton, corps={"id": "x", "texte": "a"})
        self.assertEqual(statut, 400)
        self.assertIn("Session inconnue", json.loads(corps)["erreur"])

    # --- Host / Origin (DNS rebinding, autres sites) ---

    def test_host_etranger_refuse_meme_avec_jeton(self):
        for hote in ("evil.com", f"evil.com:{self.port}", "127.0.0.1:1"):
            with self.subTest(hote=hote):
                self.assertEqual(self.requete("GET", "/chat/etat", jeton=self.jeton, hote=hote)[0], 403)
                self.assertEqual(self.requete("POST", "/chat/envoyer", jeton=self.jeton, hote=hote, corps={})[0], 403)

    def test_origin_etrangere_refusee_meme_avec_jeton(self):
        for origine in ("http://evil.com", "null", f"http://127.0.0.1:{self.port + 1}"):
            with self.subTest(origine=origine):
                self.assertEqual(self.requete("GET", "/chat/etat", jeton=self.jeton, origine=origine)[0], 403)
                self.assertEqual(self.requete("POST", "/chat/envoyer", jeton=self.jeton, origine=origine,
                                              corps={})[0], 403)

    def test_origin_locale_acceptee(self):
        self.assertEqual(self.requete("GET", "/chat/etat", jeton=self.jeton,
                                      origine=f"http://127.0.0.1:{self.port}")[0], 200)

    # --- page, flux public, hooks ---

    def test_page_donne_le_jeton_seulement_en_local(self):
        statut, corps = self.requete("GET", "/")
        self.assertEqual(statut, 200)
        self.assertIn(f'<meta name="jeton" content="{self.jeton}">'.encode(), corps)
        statut, corps = self.requete("GET", "/", hote="evil.com")
        self.assertEqual(statut, 403)
        self.assertNotIn(self.jeton.encode(), corps)

    def test_etat_et_flux_refuses_hors_local(self):
        self.assertEqual(self.requete("GET", "/etat", hote="evil.com")[0], 403)
        self.assertEqual(self.requete("GET", "/flux", hote="evil.com")[0], 403)

    def test_evenement_hook(self):
        self.assertEqual(self.requete("POST", "/evenement", corps={})[0], 204)
        self.assertEqual(self.requete("POST", "/evenement", hote="evil.com", corps={})[0], 404)
        self.assertEqual(self.requete("POST", "/evenement", origine="http://evil.com", corps={})[0], 404)


class Alertes(unittest.TestCase):
    def test_lecture_du_tableau(self):
        texte = ("| Projet | Visibilité | Fiche à jour au | Dernier commit | Alertes | Améliorations proposées |\n"
                 "|---|---|---|---|---|---|\n"
                 "| `a` | privé | 2026-12-01 | 2026-12-01 | RAS | - |\n"
                 "| `b-c` | public | 2026-12-01 | 2026-12-01 | pas cloné ; 2 commit(s) non poussé(s) | x ; y |\n")
        self.assertEqual(serveur.alertes_du_tableau(texte), {"b-c": ["pas cloné", "2 commit(s) non poussé(s)"]})
        self.assertEqual(serveur.alertes_du_tableau(""), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
