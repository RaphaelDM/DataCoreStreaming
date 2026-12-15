"""Actualise les indicateurs clients puis attribue les segments avec le modèle actif."""
from datetime import datetime, timezone

from airflow.sdk import dag, task

CONNEXION = "olist_postgres"


@dag(
    schedule="*/2 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    tags=["olist", "indicateurs", "segments"],
)
def olist_indicateurs_segments():

    @task
    def actualiser_indicateurs():
        from airflow.providers.postgres.hooks.postgres import PostgresHook
        import indicateurs

        conn = PostgresHook(postgres_conn_id=CONNEXION).get_conn()
        try:
            resultat = indicateurs.actualiser(conn)
        finally:
            conn.close()
        print(resultat)
        return resultat

    @task
    def attribuer_segments(resultat):
        if not resultat["commandes_nouvelles"]:
            print("Aucune nouvelle commande : les indicateurs et segments sont à jour.")
            return

        from airflow.providers.postgres.hooks.postgres import PostgresHook
        import clustering

        hook = PostgresHook(postgres_conn_id=CONNEXION)
        verrou = hook.get_conn()
        try:
            with clustering.verrouiller_modeles(verrou):
                version = clustering.derniere_version()
                prep, kmeans, noms, _ = clustering.charger_modele(version)
                conn = hook.get_conn()
                try:
                    df = clustering.lire_indicateurs(conn)
                    if df.empty:
                        raise ValueError("Aucun indicateur client à segmenter")
                    segments = clustering.attribuer_segments(df, prep, kmeans, noms)
                    resultat_segments = clustering.enregistrer_segments(
                        conn, segments, version
                    )
                finally:
                    conn.close()
            print(f"Modèle {version} : {resultat_segments}")
        finally:
            verrou.close()

    resultat = actualiser_indicateurs()
    attribuer_segments(resultat)


olist_indicateurs_segments()
