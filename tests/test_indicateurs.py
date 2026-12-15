"""Mise à jour incrémentale : la récence se compte depuis la dernière commande de TOUT le jeu."""
import pandas as pd

import agregations


def commandes(uid, dates, montant=100.0):
    return pd.DataFrame({
        "customer_unique_id": uid, "order_id": [f"{uid}{i}" for i in range(len(dates))],
        "order_purchase_timestamp": pd.to_datetime(dates, utc=True), "montant_total": montant,
        "est_annulee": False, "customer_state": "SP", "nb_articles": 1, "nb_categories": 1,
        "note": 5.0, "retard_jours": -2.0, "delai_livraison_jours": 8.0,
        "paye_en_plusieurs_fois": False,
    })


def test_recence_avec_date_de_reference_globale():
    c = commandes("a", ["2018-08-01"])
    seul = agregations.indicateurs_clients(c)
    assert seul.recence_jours.iloc[0] == 0                       # référence = sa propre commande
    ref = pd.Timestamp("2018-09-01", tz="UTC")
    global_ = agregations.indicateurs_clients(c, date_reference=ref)
    assert global_.recence_jours.iloc[0] == 31
