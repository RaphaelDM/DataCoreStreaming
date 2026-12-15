"""Réentraîne manuellement le clustering et publie une nouvelle version."""
from datetime import datetime, timezone

from airflow.sdk import dag, task

CONNEXION = "olist_postgres"


@dag(
    schedule=None,
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    tags=["olist", "clustering", "reentrainement"],
)
def olist_reentrainement():

    @task
    def entrainer_nouvelle_version():
        from airflow.providers.postgres.hooks.postgres import PostgresHook
        import clustering

        hook = PostgresHook(postgres_conn_id=CONNEXION)
        verrou = hook.get_conn()
        try:
            with clustering.verrouiller_modeles(verrou):
                version = clustering.prochaine_version()
                clustering.main(version)
        finally:
            verrou.close()
        print(f"Réentraînement terminé : modèle {version}")
        return version

    entrainer_nouvelle_version()


olist_reentrainement()
