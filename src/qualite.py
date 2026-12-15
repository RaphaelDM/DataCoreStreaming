"""Contrôles de qualité (DAG `olist_qualite`, toutes les 10 minutes).

Chaque contrôle renvoie un dict {controle, ok, valeur, seuil, detail} ; le DAG fait
échouer (rouge) la tâche d'un contrôle qui ne passe pas. Aucun contrôle ne modifie les
données : ils mesurent, c'est tout.

Périmètre : les anomalies de l'historique Olist ont été auditées et documentées en
demi-journée 1 (par ex. 775 commandes sans article, dont 8 qui ne sont ni annulées ni
indisponibles). Les contrôles « commande » portent donc sur les commandes arrivées après
la fin du jeu Olist, c'est-à-dire celles de la boutique, chargées par Airflow.
"""
import time
from pathlib import Path

FIN_HISTORIQUE = "2018-12-31"        # le jeu Olist s'arrête en octobre 2018
TOLERANCE_PAIEMENT = 0.01            # R$ : même tolérance qu'à l'ingestion
ATTENTE_MAX_MINUTES = 10             # fraîcheur : aucun fichier n'attend plus longtemps
FENETRE_PAIEMENTS_HEURES = 24        # « commandes récentes »


def _resultat(controle, ok, valeur, seuil, detail=""):
    return {"controle": controle, "ok": bool(ok), "valeur": valeur, "seuil": seuil,
            "detail": detail}


def _un(cur, requete, params=None):
    cur.execute(requete, params)
    return cur.fetchone()[0]


# ---------------------------------------------------------------- données

def commandes_sans_article(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT o.order_id FROM silver.commandes o
            WHERE o.order_purchase_timestamp > %s
              AND NOT EXISTS (SELECT 1 FROM silver.articles a WHERE a.order_id = o.order_id)""",
                    (FIN_HISTORIQUE,))
        ids = [r[0] for r in cur.fetchall()]
    return _resultat("commandes sans article", not ids, len(ids), 0,
                     f"ex. {ids[0]}" if ids else "")


def montants_negatifs(conn):
    with conn.cursor() as cur:
        n = _un(cur, """
            SELECT (SELECT count(*) FROM silver.articles  WHERE price < 0 OR freight_value < 0)
                 + (SELECT count(*) FROM silver.paiements WHERE payment_value < 0)
                 + (SELECT count(*) FROM gold.fait_ventes WHERE prix < 0 OR frais_port < 0)""")
    return _resultat("montants négatifs", n == 0, n, 0)


def clients_sans_position(conn):
    with conn.cursor() as cur:
        n = _un(cur, """SELECT count(*) FROM gold.dim_client
                        WHERE est_courant AND (latitude IS NULL OR longitude IS NULL)""")
    return _resultat("clients sans position", n == 0, n, 0, "lignes courantes de dim_client")


def paiements_egaux_articles(conn, fenetre_heures=FENETRE_PAIEMENTS_HEURES,
                             tolerance=TOLERANCE_PAIEMENT):
    """Commandes récentes : total payé = prix + port des articles, à la tolérance près."""
    with conn.cursor() as cur:
        cur.execute("""
            WITH recentes AS (
                SELECT order_id FROM silver.commandes
                WHERE order_purchase_timestamp > now() - make_interval(hours => %s)
            ), a AS (
                SELECT order_id, sum(price + freight_value) AS total
                FROM silver.articles WHERE order_id IN (SELECT order_id FROM recentes)
                GROUP BY order_id
            ), p AS (
                SELECT order_id, sum(payment_value) AS total
                FROM silver.paiements WHERE order_id IN (SELECT order_id FROM recentes)
                GROUP BY order_id
            )
            SELECT r.order_id, a.total, p.total
            FROM recentes r LEFT JOIN a USING (order_id) LEFT JOIN p USING (order_id)
            WHERE a.total IS NULL OR p.total IS NULL OR abs(a.total - p.total) > %s""",
                    (fenetre_heures, tolerance))
        ecarts = cur.fetchall()
        n_recentes = _un(cur, """SELECT count(*) FROM silver.commandes
                                 WHERE order_purchase_timestamp > now() - make_interval(hours => %s)""",
                         (fenetre_heures,))
    detail = f"{n_recentes} commande(s) des dernières {fenetre_heures} h vérifiée(s)"
    if ecarts:
        oid, art, pay = ecarts[0]
        detail += f" ; ex. {oid} : articles {art}, paiements {pay}"
    return _resultat("paiements = articles", not ecarts, len(ecarts), 0, detail)


def etoile_coherente(conn):
    """CA de fait_ventes = CA des tables nettoyées, et aucun fait sans sa dimension."""
    with conn.cursor() as cur:
        cur.execute("SELECT coalesce(sum(prix), 0), count(*) FROM gold.fait_ventes")
        ca_etoile, n_etoile = cur.fetchone()
        cur.execute("SELECT coalesce(sum(price), 0), count(*) FROM silver.articles")
        ca_silver, n_silver = cur.fetchone()
        orphelins = _un(cur, """
            SELECT count(*) FROM gold.fait_ventes f
            WHERE NOT EXISTS (SELECT 1 FROM gold.dim_client  d WHERE d.client_key  = f.client_key)
               OR NOT EXISTS (SELECT 1 FROM gold.dim_produit d WHERE d.produit_key = f.produit_key)
               OR NOT EXISTS (SELECT 1 FROM gold.dim_vendeur d WHERE d.vendeur_key = f.vendeur_key)
               OR NOT EXISTS (SELECT 1 FROM gold.dim_date    d WHERE d.date_key    = f.date_key)""")
    ok = ca_etoile == ca_silver and n_etoile == n_silver and orphelins == 0
    detail = (f"CA étoile {ca_etoile} / silver {ca_silver} ; lignes {n_etoile} / {n_silver} ; "
              f"faits sans dimension {orphelins}")
    return _resultat("étoile cohérente", ok, float(ca_etoile - ca_silver), 0, detail)


# ---------------------------------------------------------------- fichiers

def fraicheur_entrantes(entrantes, attente_max=ATTENTE_MAX_MINUTES, maintenant=None):
    """Aucun CSV final n'attend dans entrantes/ depuis plus de `attente_max` minutes."""
    import ingestion
    maintenant = maintenant or time.time()
    fichiers = ingestion.fichiers_en_attente(Path(entrantes), limite=None)
    ages = sorted(((maintenant - f.stat().st_mtime) / 60 for f in fichiers), reverse=True)
    trop_vieux = [a for a in ages if a > attente_max]
    detail = (f"{len(fichiers)} fichier(s) en attente, le plus ancien depuis {ages[0]:.1f} min"
              if ages else "aucun fichier en attente")
    return _resultat("fraîcheur entrantes/", not trop_vieux, len(trop_vieux), attente_max, detail)


def volume_rejets(rejetees, seuil, maintenant=None):
    """Fichiers rejetés sur la dernière heure. On compte les .txt de raison : ils sont écrits
    au moment du rejet (le CSV déplacé garde, lui, sa date de création par la boutique)."""
    maintenant = maintenant or time.time()
    n = sum(1 for f in Path(rejetees).glob("*.txt") if maintenant - f.stat().st_mtime <= 3600)
    return _resultat("volume de rejets (1 h)", n <= seuil, n, seuil,
                     f"{n} fichier(s) rejeté(s) sur la dernière heure")


def enregistrer(conn, run_id, resultat):
    """Garde chaque mesure dans public.journal_qualite (historique des contrôles)."""
    with conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS public.journal_qualite (
                run_id    TEXT NOT NULL,
                controle  TEXT NOT NULL,
                ok        BOOLEAN NOT NULL,
                valeur    DOUBLE PRECISION,
                seuil     DOUBLE PRECISION,
                detail    TEXT,
                mesure_le TIMESTAMPTZ NOT NULL DEFAULT now(),
                PRIMARY KEY (run_id, controle)
            )""")
        cur.execute("""
            INSERT INTO public.journal_qualite (run_id, controle, ok, valeur, seuil, detail)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (run_id, controle) DO UPDATE
               SET ok = EXCLUDED.ok, valeur = EXCLUDED.valeur, seuil = EXCLUDED.seuil,
                   detail = EXCLUDED.detail, mesure_le = now()""",
                    (run_id, resultat["controle"], resultat["ok"], resultat["valeur"],
                     resultat["seuil"], resultat["detail"]))
