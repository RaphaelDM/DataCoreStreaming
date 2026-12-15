"""Mise à jour des commandes gold et des indicateurs clients depuis silver."""
import numpy as np
import pandas as pd
from psycopg2 import sql
from psycopg2.extras import execute_values

import agregations


def _lire(conn, table):
    with conn.cursor() as cur:
        cur.execute(f"SELECT * FROM {table}")
        return pd.DataFrame(cur.fetchall(), columns=[colonne.name for colonne in cur.description])


def _commandes_gold(conn):
    silver = {
        table: _lire(conn, f"silver.{table}")
        for table in (
            "commandes", "clients", "articles", "paiements", "avis",
            "produits", "vendeurs", "geolocalisation", "traductions",
        )
    }

    silver["produits"] = silver["produits"].merge(
        silver["traductions"], on="product_category_name", how="left"
    )
    silver["produits"]["product_category_name_english"] = (
        silver["produits"]["product_category_name_english"]
        .fillna(silver["produits"]["product_category_name"])
    )

    commandes = agregations.enrichir_commandes(silver["commandes"])
    geo_cp = agregations.geo_par_code_postal(silver["geolocalisation"])
    clients = silver["clients"].merge(
        _lire(conn, "public.client_geo"), on="customer_id", how="left"
    )
    positions_clients = (
        commandes[["order_id", "customer_id"]]
        .merge(
            clients[["customer_id", "latitude", "longitude", "customer_state"]],
            on="customer_id",
            how="left",
        )
        .drop(columns="customer_id")
    )
    positions_vendeurs = (
        silver["vendeurs"]
        .merge(
            geo_cp,
            left_on="seller_zip_code_prefix",
            right_on="geolocation_zip_code_prefix",
            how="left",
        )[["seller_id", "lat", "lng", "seller_state"]]
    )
    avis = agregations.avis_par_commande(silver["avis"])
    return agregations.table_commandes(
        commandes,
        clients,
        agregations.articles_par_commande(silver["articles"], silver["produits"]),
        agregations.paiements_par_commande(silver["paiements"]),
        avis,
        agregations.distance_par_commande(
            silver["articles"], positions_clients, positions_vendeurs
        ),
    )


def _valeur_python(valeur):
    if pd.isna(valeur):
        return None
    if isinstance(valeur, pd.Timestamp):
        return valeur.to_pydatetime()
    if isinstance(valeur, np.generic):
        return valeur.item()
    return valeur


def _upsert_frame(conn, cur, table, frame, cle):
    cur.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_schema = 'gold' AND table_name = %s
        ORDER BY ordinal_position
        """,
        (table,),
    )
    colonnes_table = [row[0] for row in cur.fetchall()]
    if not colonnes_table:
        raise RuntimeError(f"La table gold.{table} doit être initialisée avant le DAG")

    colonnes = [colonne for colonne in colonnes_table if colonne in frame.columns]
    manquantes = set(colonnes_table).difference(colonnes)
    if manquantes:
        raise ValueError(f"Colonnes absentes pour gold.{table} : {sorted(manquantes)}")
    if cle not in colonnes:
        raise ValueError(f"Clé {cle} absente de gold.{table}")
    if frame.empty:
        return 0

    colonnes_sql = sql.SQL(", ").join(map(sql.Identifier, colonnes))
    mises_a_jour = sql.SQL(", ").join(
        sql.SQL("{} = EXCLUDED.{}").format(sql.Identifier(col), sql.Identifier(col))
        for col in colonnes if col != cle
    )
    requete = sql.SQL(
        "INSERT INTO gold.{} ({}) VALUES %s "
        "ON CONFLICT ({}) DO UPDATE SET {}"
    ).format(sql.Identifier(table), colonnes_sql, sql.Identifier(cle), mises_a_jour)
    lignes = [
        tuple(_valeur_python(valeur) for valeur in ligne)
        for ligne in frame[colonnes].itertuples(index=False, name=None)
    ]
    execute_values(cur, requete.as_string(conn), lignes, page_size=1000)
    return len(lignes)


def actualiser(conn):
    """Recalcule les tables dérivées si silver contient de nouvelles commandes."""
    with conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("""
                SELECT count(*)
                FROM silver.commandes s
                LEFT JOIN gold.commandes g USING (order_id)
                WHERE g.order_id IS NULL
            """)
            nouvelles_commandes = cur.fetchone()[0]
            if not nouvelles_commandes:
                return {"commandes_nouvelles": 0, "indicateurs": 0, "clients_dimension": 0}

            commandes = _commandes_gold(conn)
            indicateurs = agregations.indicateurs_clients(commandes)
            commandes_maj = _upsert_frame(conn, cur, "commandes", commandes, "order_id")
            indicateurs_maj = _upsert_frame(
                conn, cur, "indicateurs_clients", indicateurs, "customer_unique_id"
            )

            cur.execute("""
                INSERT INTO gold.dim_client
                    (customer_unique_id, code_postal, ville, etat, latitude, longitude,
                     date_debut, est_courant)
                SELECT DISTINCT ON (c.customer_unique_id)
                       c.customer_unique_id, c.customer_zip_code_prefix, c.customer_city,
                       c.customer_state, g.latitude, g.longitude,
                       TIMESTAMPTZ '2000-01-01 00:00:00+00', TRUE
                FROM silver.clients c
                JOIN silver.commandes o ON o.customer_id = c.customer_id
                LEFT JOIN public.client_geo g ON g.customer_id = c.customer_id
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM gold.dim_client d
                    WHERE d.customer_unique_id = c.customer_unique_id
                )
                ORDER BY c.customer_unique_id, o.order_purchase_timestamp DESC
            """)
            clients_dimension = cur.rowcount

            return {
                "commandes_nouvelles": nouvelles_commandes,
                "commandes_actualisees": commandes_maj,
                "indicateurs": indicateurs_maj,
                "clients_dimension": clients_dimension,
            }
