"""Contrôles de qualité, toutes les 10 minutes.

Une tâche par contrôle (en parallèle) : celle dont le contrôle ne passe pas échoue, donc
le DAG passe au rouge et l'on voit tout de suite lequel. Chaque mesure est aussi gardée
dans public.journal_qualite.

- commandes sans article, montants négatifs, clients sans position ;
- paiements = articles pour les commandes récentes (tolérance 0,01 R$) ;
- fraîcheur : aucun fichier n'attend dans entrantes/ depuis plus de 10 minutes ;
- volume : fichiers rejetés sur la dernière heure <= variable Airflow
  `qualite_seuil_rejets_heure` (modifiable dans Admin > Variables, sans toucher au code) ;
- étoile : CA de fait_ventes = CA des tables nettoyées, aucun fait sans dimension.

Toute la logique est dans src/qualite.py.
"""
from datetime import datetime, timezone
from pathlib import Path

from airflow.sdk import Variable, dag, get_current_context, task

CONNEXION = "olist_postgres"
DONNEES = Path("/opt/airflow/donnees")
SEUIL_REJETS_DEFAUT = 5


def _verifier(resultat):
    """Journalise la mesure puis fait échouer la tâche si le contrôle ne passe pas."""
    from airflow.providers.postgres.hooks.postgres import PostgresHook
    import qualite
    conn = PostgresHook(postgres_conn_id=CONNEXION).get_conn()
    try:
        qualite.enregistrer(conn, get_current_context()["run_id"], resultat)
    finally:
        conn.close()
    etat = "OK" if resultat["ok"] else "ÉCHEC"
    print(f"[{etat}] {resultat['controle']} : valeur {resultat['valeur']} "
          f"(seuil {resultat['seuil']}) {resultat['detail']}")
    if not resultat["ok"]:
        raise ValueError(f"Contrôle qualité en échec : {resultat['controle']} — {resultat['detail']}")
    return resultat


def _controle_sql(nom_fonction):
    from airflow.providers.postgres.hooks.postgres import PostgresHook
    import qualite
    conn = PostgresHook(postgres_conn_id=CONNEXION).get_conn()
    try:
        resultat = getattr(qualite, nom_fonction)(conn)
    finally:
        conn.close()
    return _verifier(resultat)


@dag(
    schedule="*/10 * * * *",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    default_args={"retries": 0},      # un contrôle rouge doit se voir tout de suite
    tags=["olist", "qualite"],
)
def olist_qualite():

    @task
    def commandes_sans_article():
        return _controle_sql("commandes_sans_article")

    @task
    def montants_negatifs():
        return _controle_sql("montants_negatifs")

    @task
    def clients_sans_position():
        return _controle_sql("clients_sans_position")

    @task
    def paiements_egaux_articles():
        return _controle_sql("paiements_egaux_articles")

    @task
    def fraicheur_entrantes():
        import qualite
        return _verifier(qualite.fraicheur_entrantes(DONNEES / "entrantes"))

    @task
    def volume_rejets():
        import qualite
        seuil = int(Variable.get("qualite_seuil_rejets_heure", default=SEUIL_REJETS_DEFAUT))
        return _verifier(qualite.volume_rejets(DONNEES / "rejetees", seuil))

    @task
    def etoile_coherente():
        return _controle_sql("etoile_coherente")

    commandes_sans_article()
    montants_negatifs()
    clients_sans_position()
    paiements_egaux_articles()
    fraicheur_entrantes()
    volume_rejets()
    etoile_coherente()


olist_qualite()
