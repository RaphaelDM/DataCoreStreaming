"""Indicateurs, segments et modèle en étoile des clients touchés par l'ingestion.

Pas d'horaire : le DAG se lance quand l'ingestion a mis à jour l'asset
`x-olist://postgres/olist/silver/commandes` (vue « Assets » de l'interface).

    actualiser_indicateurs ──► mettre_a_jour_etoile ──► attribuer_segments ──► horodater

1. gold.commandes pour les nouvelles commandes, puis indicateurs_clients pour leurs seuls
   clients (pas les 95 000) ;
2. étoile : dimensions (date, produit, vendeur, client) AVANT les faits (fait_ventes) ;
3. segment des clients touchés avec le modèle actif (predict, sans réentraîner), SCD 2 dans
   dim_client (d'où l'ordre : la ligne dim_client doit exister avant) ;
4. heure de mise à jour affichée en haut du dashboard.

Toute la logique est dans src/indicateurs.py et src/clustering.py.
"""
from datetime import datetime, timezone

from airflow.sdk import Asset, dag, task

CONNEXION = "olist_postgres"
COMMANDES = Asset(name="silver_commandes", uri="x-olist://postgres/olist/silver/commandes")   # même URI que dans le DAG d'ingestion


def _connexion():
    from airflow.providers.postgres.hooks.postgres import PostgresHook
    return PostgresHook(postgres_conn_id=CONNEXION).get_conn()


@dag(
    schedule=[COMMANDES],
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    tags=["olist", "indicateurs", "segments", "etoile"],
)
def olist_indicateurs_segments():

    @task
    def actualiser_indicateurs():
        import indicateurs
        conn = _connexion()
        try:
            resultat = indicateurs.actualiser_commandes_et_indicateurs(conn)
        finally:
            conn.close()
        print(f"{resultat['commandes']} commande(s) intégrée(s), "
              f"{len(resultat['clients'])} client(s) touché(s)")
        return resultat["clients"]

    @task
    def mettre_a_jour_etoile():
        import indicateurs
        conn = _connexion()
        try:
            resultat = indicateurs.mettre_a_jour_etoile(conn)
        finally:
            conn.close()
        print(resultat)
        return resultat

    @task
    def attribuer_segments(clients):
        import clustering
        import indicateurs
        conn = _connexion()
        try:
            # clients touchés + rattrapage de ceux qu'un passage en échec aurait laissés sans segment
            uids = sorted(set(clients) | set(indicateurs.clients_sans_segment(conn)))
            if not uids:
                print("Aucun client à segmenter.")
                return {}
            with clustering.verrouiller_modeles(conn):   # pas pendant une publication de modèle
                version = clustering.version_active(conn)
                prep, kmeans, noms, _ = clustering.charger_modele(version)
                df = clustering.lire_indicateurs(conn, uids=uids)
                segments = clustering.attribuer_segments(df, prep, kmeans, noms)
                resultat = clustering.enregistrer_segments(conn, segments, version)
        finally:
            conn.close()
        print(f"modèle {version}, {len(uids)} client(s) : {resultat}")
        print(segments.groupby("segment").size().to_string())
        return resultat

    @task
    def horodater():
        import indicateurs
        conn = _connexion()
        try:
            heure = indicateurs.horodater(conn)
        finally:
            conn.close()
        print(f"données mises à jour à {heure}")

    clients = actualiser_indicateurs()
    etoile = mettre_a_jour_etoile()
    segments = attribuer_segments(clients)
    clients >> etoile >> segments >> horodater()


olist_indicateurs_segments()
