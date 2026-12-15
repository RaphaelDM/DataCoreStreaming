"""Contrôles sur les fichiers (les contrôles SQL sont vérifiés dans Airflow)."""
import os
import time

import qualite


def fichier(dossier, nom, age_minutes):
    chemin = dossier / nom
    chemin.write_text("x", encoding="utf-8")
    t = time.time() - age_minutes * 60
    os.utime(chemin, (t, t))
    return chemin


def test_fraicheur_ok_si_les_fichiers_sont_recents(tmp_path):
    fichier(tmp_path, "commande_20261215T100000Z_a.csv", 3)
    r = qualite.fraicheur_entrantes(tmp_path)
    assert r["ok"] and r["valeur"] == 0


def test_fraicheur_echoue_si_un_fichier_attend_plus_de_10_minutes(tmp_path):
    fichier(tmp_path, "commande_20261215T100000Z_a.csv", 15)
    fichier(tmp_path, "commande_20261215T100500Z_b.csv", 2)
    r = qualite.fraicheur_entrantes(tmp_path)
    assert not r["ok"] and r["valeur"] == 1
    assert "15." in r["detail"]


def test_fraicheur_ignore_les_fichiers_temporaires(tmp_path):
    fichier(tmp_path, ".commande_20261215T100000Z_a.csv.tmp", 30)
    assert qualite.fraicheur_entrantes(tmp_path)["ok"]


def test_volume_de_rejets_compte_la_derniere_heure(tmp_path):
    for i in range(3):
        fichier(tmp_path, f"commande_{i}.csv.txt", 10)
    fichier(tmp_path, "commande_vieux.csv.txt", 90)          # plus d'une heure : ignoré
    assert qualite.volume_rejets(tmp_path, seuil=3)["ok"]
    r = qualite.volume_rejets(tmp_path, seuil=2)
    assert not r["ok"] and r["valeur"] == 3
