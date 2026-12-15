"""Mise à jour incrémentale de gold après l'ingestion (DAG `olist_indicateurs_segments`).

Seules les commandes chargées dans silver par l'ingestion et pas encore dans gold sont
traitées, et seuls leurs clients voient leurs indicateurs recalculés (pas les 95 000) :

1. `actualiser_commandes_et_indicateurs` : gold.commandes (nouvelles commandes) puis
   gold.indicateurs_clients (clients touchés), dans une transaction ;
2. `mettre_a_jour_etoile` : dimensions d'abord (date, produit, vendeur, client), faits
   ensuite (gold.fait_ventes), dans une transaction ;
3. le DAG attribue ensuite un segment aux clients touchés (clustering.py, predict) ;
4. `horodater` : l'heure de mise à jour affichée en haut du dashboard.

Les calculs réutilisent agregations.py, les mêmes fonctions que pour l'historique.
Chaque étape repère elle-même ce qui lui manque (silver absent de gold, articles absents de
fait_ventes) : si une étape échoue, le passage suivant la rattrape. Tout est rejouable
(ON CONFLICT) : relancer le DAG ne crée aucun doublon.
"""
import numpy as np
import pandas as pd
from psycopg2 import sql
from psycopg2.extras import execute_values

import agregations

# OID PostgreSQL -> conversion pandas. psycopg2 renvoie les NUMERIC en Decimal et les entiers
# NULL en objets : agregations.py, écrit pour des Parquet, attend des float et des datetime.
_OID_DATES = {1114, 1184}                  # timestamp, timestamptz
_OID_NOMBRES = {20, 21, 23, 700, 701, 1700}  # int8, int2, int4, float4, float8, numeric
_OID_TEXTES = {25, 1042, 1043}             # text, char(n), varchar


def lire(conn, requete, params=None):
    """Résultat d'une requête en DataFrame, avec des types utilisables par agregations.py."""
    with conn.cursor() as cur:
        cur.execute(requete, params)
        df = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description])
        types = {c.name: c.type_code for c in cur.description}
    for col, oid in types.items():
        if oid in _OID_DATES:
            df[col] = pd.to_datetime(df[col], utc=True)
        elif oid in _OID_NOMBRES:
            df[col] = pd.to_numeric(df[col]).astype(float)
        elif oid in _OID_TEXTES:
            df[col] = df[col].astype("object").where(df[col].notna(), None)
            df[col] = df[col].map(lambda v: v.rstrip() if isinstance(v, str) else v)  # char(n)
    return df


# ---------------------------------------------------------------- 1. commandes et indicateurs

def nouvelles_commandes(cur):
    """Commandes chargées dans silver par l'ingestion mais pas encore dans gold."""
    cur.execute("""
        SELECT s.order_id
        FROM silver.commandes s
        LEFT JOIN gold.commandes g USING (order_id)
        WHERE g.order_id IS NULL""")
    return [r[0] for r in cur.fetchall()]


def construire_commandes_gold(conn, order_ids):
    """Lignes de gold.commandes pour ces commandes seulement (mêmes calculs que pipeline.py)."""
    ids = (list(order_ids),)
    commandes = lire(conn, "SELECT * FROM silver.commandes WHERE order_id = ANY(%s)", ids)
    # Position du client : client_geo (fourni par le TP) ; un client de la boutique n'y est
    # pas, on prend alors le point médian de son code postal (gold.geo_par_code_postal).
    clients = lire(conn, """
        SELECT DISTINCT c.*,
               COALESCE(g.latitude::float8,  cp.lat) AS latitude,
               COALESCE(g.longitude::float8, cp.lng) AS longitude
        FROM silver.clients c
        JOIN silver.commandes o ON o.customer_id = c.customer_id
        LEFT JOIN public.client_geo g ON g.customer_id = c.customer_id
        LEFT JOIN gold.geo_par_code_postal cp
               ON cp.geolocation_zip_code_prefix = c.customer_zip_code_prefix
        WHERE o.order_id = ANY(%s)""", ids)
    articles = lire(conn, "SELECT * FROM silver.articles WHERE order_id = ANY(%s)", ids)
    produits = lire(conn, """
        SELECT p.*, COALESCE(t.product_category_name_english, p.product_category_name)
                    AS product_category_name_english
        FROM silver.produits p
        LEFT JOIN silver.traductions t USING (product_category_name)
        WHERE p.product_id IN (SELECT product_id FROM silver.articles WHERE order_id = ANY(%s))""",
                    ids)
    paiements = lire(conn, "SELECT * FROM silver.paiements WHERE order_id = ANY(%s)", ids)
    avis = lire(conn, "SELECT * FROM silver.avis WHERE order_id = ANY(%s)", ids)
    vendeurs = lire(conn, """
        SELECT v.seller_id, cp.lat, cp.lng, v.seller_state
        FROM silver.vendeurs v
        LEFT JOIN gold.geo_par_code_postal cp
               ON cp.geolocation_zip_code_prefix = v.seller_zip_code_prefix
        WHERE v.seller_id IN (SELECT seller_id FROM silver.articles WHERE order_id = ANY(%s))""",
                    ids)

    enrichies = agregations.enrichir_commandes(commandes)
    positions_clients = (enrichies[["order_id", "customer_id"]]
                         .merge(clients[["customer_id", "latitude", "longitude", "customer_state"]],
                                on="customer_id")
                         .drop(columns="customer_id"))
    t = agregations.table_commandes(
        enrichies, clients,
        agregations.articles_par_commande(articles, produits),
        agregations.paiements_par_commande(paiements),
        agregations.avis_par_commande(avis),
        agregations.distance_par_commande(articles, positions_clients, vendeurs))

    # numero_commande_client est compté dans le lot : on ajoute les commandes que la personne
    # avait déjà dans gold (un client qui revient n'est pas un nouveau client).
    avant = lire(conn, """
        SELECT customer_unique_id, count(*) AS deja
        FROM gold.commandes WHERE customer_unique_id = ANY(%s)
        GROUP BY customer_unique_id""", (t["customer_unique_id"].unique().tolist(),))
    t = t.merge(avant, on="customer_unique_id", how="left")
    t["numero_commande_client"] = t["numero_commande_client"] + t["deja"].fillna(0).astype(int)
    t["client_revenu"] = t["numero_commande_client"] > 1
    return t.drop(columns="deja")


def date_reference_recence(conn):
    """Dernière vraie commande de tout gold (même définition qu'agregations.indicateurs_clients)."""
    with conn.cursor() as cur:
        cur.execute("""SELECT max(order_purchase_timestamp) FROM gold.commandes
                       WHERE NOT est_annulee AND montant_total IS NOT NULL""")
        return pd.Timestamp(cur.fetchone()[0]).tz_convert("UTC")


def indicateurs_des_clients(conn, uids):
    """Indicateurs recalculés pour ces personnes, à partir de TOUTES leurs commandes gold."""
    commandes = lire(conn, "SELECT * FROM gold.commandes WHERE customer_unique_id = ANY(%s)",
                     (list(uids),))
    for col in ("est_annulee", "paye_en_plusieurs_fois"):
        commandes[col] = commandes[col].astype(bool)
    return agregations.indicateurs_clients(commandes, date_reference_recence(conn))


def _valeur_python(valeur, type_sql):
    if valeur is None or (not isinstance(valeur, (list, tuple, np.ndarray)) and pd.isna(valeur)):
        return None
    if isinstance(valeur, pd.Timestamp):
        return valeur.to_pydatetime()
    if isinstance(valeur, np.generic):
        valeur = valeur.item()
    if type_sql == "text" and isinstance(valeur, bool):
        return str(valeur)          # gold stocke certains booléens en texte ('True' / 'False')
    if type_sql in ("bigint", "integer") and isinstance(valeur, float):
        return int(round(valeur))
    return valeur


def upsert(cur, table, frame, cle):
    """INSERT … ON CONFLICT (cle) DO UPDATE dans gold.<table>. Toutes les colonnes de la table
    doivent être présentes dans `frame` (sinon le calcul a dérivé de pipeline.py)."""
    cur.execute("""SELECT column_name, data_type FROM information_schema.columns
                   WHERE table_schema = 'gold' AND table_name = %s
                   ORDER BY ordinal_position""", (table,))
    colonnes = cur.fetchall()
    if not colonnes:
        raise RuntimeError(f"gold.{table} doit être créée par src/chargement.py avant le DAG")
    manquantes = [c for c, _ in colonnes if c not in frame.columns]
    if manquantes:
        raise ValueError(f"colonnes absentes pour gold.{table} : {manquantes}")
    if frame.empty:
        return 0
    noms = [c for c, _ in colonnes]
    requete = sql.SQL("INSERT INTO gold.{} ({}) VALUES %s ON CONFLICT ({}) DO UPDATE SET {}").format(
        sql.Identifier(table),
        sql.SQL(", ").join(map(sql.Identifier, noms)),
        sql.Identifier(cle),
        sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(sql.Identifier(c))
                           for c in noms if c != cle))
    lignes = [tuple(_valeur_python(v, t) for v, (_, t) in zip(ligne, colonnes))
              for ligne in frame[noms].itertuples(index=False, name=None)]
    execute_values(cur, requete.as_string(cur), lignes, page_size=1000)
    return len(lignes)


def actualiser_commandes_et_indicateurs(conn):
    """Étape 1 du DAG. Renvoie les commandes intégrées et les clients touchés."""
    with conn:                                   # une transaction : tout ou rien
        with conn.cursor() as cur:
            ids = nouvelles_commandes(cur)
            if not ids:
                return {"commandes": 0, "clients": []}
            commandes = construire_commandes_gold(conn, ids)
            upsert(cur, "commandes", commandes, "order_id")
            uids = sorted(commandes["customer_unique_id"].unique().tolist())
            indicateurs = indicateurs_des_clients(conn, uids)
            n_ind = upsert(cur, "indicateurs_clients", indicateurs, "customer_unique_id")
    return {"commandes": len(ids), "indicateurs": n_ind, "clients": uids}


def clients_sans_segment(conn):
    """Rattrapage : personnes qui ont des indicateurs mais pas encore de segment."""
    with conn.cursor() as cur:
        cur.execute("""SELECT i.customer_unique_id FROM gold.indicateurs_clients i
                       LEFT JOIN gold.segments_clients s USING (customer_unique_id)
                       WHERE s.customer_unique_id IS NULL""")
        return [r[0] for r in cur.fetchall()]


# ---------------------------------------------------------------- 2. modèle en étoile

# Les articles de silver absents de fait_ventes : ce que l'étoile doit intégrer.
ARTICLES_A_INTEGRER = """
    SELECT DISTINCT a.order_id FROM silver.articles a
    WHERE NOT EXISTS (SELECT 1 FROM gold.fait_ventes f
                      WHERE f.order_id = a.order_id AND f.order_item_id = a.order_item_id)"""

ETOILE = [
    # --- dimensions d'abord : un fait a besoin des clés de substitution des dimensions
    ("dim_date", """
        INSERT INTO gold.dim_date
        SELECT to_char(d, 'YYYYMMDD')::int, d, extract(year FROM d)::smallint,
               extract(quarter FROM d)::smallint, extract(month FROM d)::smallint,
               to_char(d, 'YYYY-MM'), extract(day FROM d)::smallint,
               extract(isodow FROM d)::smallint,
               d < date_trunc('month', now() AT TIME ZONE 'America/Sao_Paulo')::date
        FROM (SELECT DISTINCT (order_purchase_timestamp AT TIME ZONE 'America/Sao_Paulo')::date AS d
              FROM silver.commandes WHERE order_id = ANY(%(ids)s)) x
        ON CONFLICT (date_key) DO NOTHING"""),
    ("dim_produit", """
        INSERT INTO gold.dim_produit
            (product_id, categorie, categorie_en, poids_g, longueur_cm, hauteur_cm, largeur_cm,
             volume_cm3, nb_photos)
        SELECT p.product_id, p.product_category_name,
               COALESCE(t.product_category_name_english, p.product_category_name),
               p.product_weight_g, p.product_length_cm, p.product_height_cm, p.product_width_cm,
               p.product_length_cm * p.product_height_cm * p.product_width_cm, p.product_photos_qty
        FROM silver.produits p
        LEFT JOIN silver.traductions t ON t.product_category_name = p.product_category_name
        WHERE p.product_id IN (SELECT product_id FROM silver.articles WHERE order_id = ANY(%(ids)s))
        ON CONFLICT (product_id) DO NOTHING"""),
    ("dim_vendeur", """
        INSERT INTO gold.dim_vendeur (seller_id, code_postal, ville, etat, latitude, longitude)
        SELECT v.seller_id, v.seller_zip_code_prefix, v.seller_city, v.seller_state, cp.lat, cp.lng
        FROM silver.vendeurs v
        LEFT JOIN gold.geo_par_code_postal cp ON cp.geolocation_zip_code_prefix = v.seller_zip_code_prefix
        WHERE v.seller_id IN (SELECT seller_id FROM silver.articles WHERE order_id = ANY(%(ids)s))
        ON CONFLICT (seller_id) DO NOTHING"""),
    # Nouvelle personne : adresse de sa commande la plus récente, position client_geo ou, pour
    # un client de la boutique, point médian de son code postal. Ligne valide depuis sa
    # première commande ; le segment est renseigné ensuite par l'attribution (SCD 2).
    ("dim_client", """
        INSERT INTO gold.dim_client
            (customer_unique_id, code_postal, ville, etat, latitude, longitude, date_debut, est_courant)
        SELECT DISTINCT ON (c.customer_unique_id)
               c.customer_unique_id, c.customer_zip_code_prefix, c.customer_city, c.customer_state,
               COALESCE(g.latitude, cp.lat::numeric(9,6)), COALESCE(g.longitude, cp.lng::numeric(9,6)),
               min(o.order_purchase_timestamp) OVER (PARTITION BY c.customer_unique_id), TRUE
        FROM silver.clients c
        JOIN silver.commandes o ON o.customer_id = c.customer_id
        LEFT JOIN public.client_geo g ON g.customer_id = c.customer_id
        LEFT JOIN gold.geo_par_code_postal cp ON cp.geolocation_zip_code_prefix = c.customer_zip_code_prefix
        WHERE o.order_id = ANY(%(ids)s)
          AND NOT EXISTS (SELECT 1 FROM gold.dim_client d WHERE d.customer_unique_id = c.customer_unique_id)
        ORDER BY c.customer_unique_id, o.order_purchase_timestamp DESC"""),
    # --- faits ensuite : uniquement les articles absents (rejouable sans doublon)
    ("fait_ventes", """
        INSERT INTO gold.fait_ventes
            (order_id, order_item_id, client_key, produit_key, vendeur_key, date_key,
             prix, frais_port, statut, delai_livraison_jours, en_retard, note)
        SELECT a.order_id, a.order_item_id, dc.client_key, dp.produit_key, dv.vendeur_key, dd.date_key,
               a.price, a.freight_value, o.order_status,
               CASE WHEN NOT o.dates_incoherentes AND o.order_delivered_customer_date IS NOT NULL
                    THEN round((extract(epoch FROM o.order_delivered_customer_date
                                        - o.order_purchase_timestamp) / 86400.0)::numeric, 2) END,
               CASE WHEN NOT o.dates_incoherentes AND o.order_delivered_customer_date IS NOT NULL
                    THEN o.order_delivered_customer_date > o.order_estimated_delivery_date END,
               av.review_score
        FROM silver.articles a
        JOIN silver.commandes o ON o.order_id = a.order_id
        JOIN silver.clients   c ON c.customer_id = o.customer_id
        JOIN gold.dim_client  dc ON dc.customer_unique_id = c.customer_unique_id AND dc.est_courant
        JOIN gold.dim_produit dp ON dp.product_id = a.product_id
        JOIN gold.dim_vendeur dv ON dv.seller_id = a.seller_id
        JOIN gold.dim_date    dd ON dd.date_key =
             to_char(o.order_purchase_timestamp AT TIME ZONE 'America/Sao_Paulo', 'YYYYMMDD')::int
        LEFT JOIN LATERAL (SELECT r.review_score FROM silver.avis r WHERE r.order_id = a.order_id
                           ORDER BY r.review_creation_date DESC NULLS LAST, r.review_id LIMIT 1) av ON TRUE
        WHERE a.order_id = ANY(%(ids)s)
        ON CONFLICT (order_id, order_item_id) DO NOTHING"""),
]


def mettre_a_jour_etoile(conn):
    """Étape 2 du DAG : dimensions puis faits, pour les articles absents de fait_ventes."""
    with conn:
        with conn.cursor() as cur:
            cur.execute(ARTICLES_A_INTEGRER)
            ids = [r[0] for r in cur.fetchall()]
            if not ids:
                return {"commandes": 0}
            lignes = {"commandes": len(ids)}
            for table, requete in ETOILE:
                cur.execute(requete, {"ids": ids})
                lignes[table] = cur.rowcount
            # Un article qui n'est pas arrivé dans les faits = une dimension manquante : on
            # échoue plutôt que de laisser l'étoile perdre du chiffre d'affaires en silence.
            cur.execute(ARTICLES_A_INTEGRER + " AND a.order_id = ANY(%s)", (ids,))
            restants = [r[0] for r in cur.fetchall()]
            if restants:
                raise RuntimeError(f"{len(restants)} commande(s) sans dimension, ex. {restants[0]}")
    return lignes


# ---------------------------------------------------------------- 4. heure du dashboard

def horodater(conn):
    """L'heure de mise à jour des données affichée en haut du dashboard."""
    with conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO gold.etat_donnees (source, updated_at) VALUES ('gold', now())
                ON CONFLICT (source) DO UPDATE SET updated_at = EXCLUDED.updated_at
                RETURNING updated_at""")
            return cur.fetchone()[0].isoformat()
