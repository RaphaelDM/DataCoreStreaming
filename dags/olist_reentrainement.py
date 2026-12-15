"""Réentraînement hebdomadaire du clustering (à déclencher à la main pendant le TP).

    entrainer_candidat ──► comparer ──► choisir ─┬─► publier
                                                  └─► garder_ancien

1. réentraîne KMeans sur toutes les données, avec le MÊME k que le modèle actif ;
2. compare au modèle actif : silhouette sur un échantillon fixe, taille des segments, part
   des clients qui changeraient de segment (les noms sont alignés sur l'ancien modèle) ;
3. @task.branch : publié si meilleur ET moins de 30 % de clients changent de segment ;
   sinon l'ancien est gardé et une alerte est écrite dans les journaux ;
4. chaque modèle est enregistré avec sa date dans modeles/ (vN), et ses scores dans
   gold.historique_modeles, qu'il soit publié ou non.
"""
import logging
from datetime import datetime, timezone

from airflow.sdk import dag, task

CONNEXION = "olist_postgres"
log = logging.getLogger(__name__)


def _connexion():
    from airflow.providers.postgres.hooks.postgres import PostgresHook
    return PostgresHook(postgres_conn_id=CONNEXION).get_conn()


@dag(
    schedule="@weekly",
    start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
    catchup=False,
    max_active_runs=1,
    tags=["olist", "clustering", "reentrainement"],
)
def olist_reentrainement():

    @task
    def entrainer_candidat():
        import clustering as cl
        conn = _connexion()
        try:
            active = cl.version_active(conn)
            _, _, noms_actifs, meta_actif = cl.charger_modele(active)
            df = cl.lire_indicateurs(conn)
        finally:
            conn.close()
        k = meta_actif["k"]                               # même k : segments comparables
        prep = cl.preparation()
        kmeans = cl.entrainer(prep.fit_transform(df[cl.VARIABLES]), k)
        version = cl.prochaine_version()
        date = datetime.now(timezone.utc).isoformat()
        meta = {"version": version, "date_entrainement": date, "k": k,
                "variables": cl.VARIABLES, "variables_log": cl.VARIABLES_LOG,
                "noms": {str(i): n for i, n in cl.nommer_segments(kmeans.cluster_centers_).items()},
                "nb_clients": len(df), "compare_a": active}
        cl.enregistrer_modele(prep, kmeans, meta, version)
        print(f"candidat {version} entraîné sur {len(df)} clients (k = {k}), comparé à {active}")
        return {"version": version, "active": active, "date": date, "k": k}

    @task
    def comparer(candidat):
        import json
        import clustering as cl
        conn = _connexion()
        try:
            df = cl.lire_indicateurs(conn)
        finally:
            conn.close()
        prep_a, km_a, noms_a, _ = cl.charger_modele(candidat["active"])
        prep_n, km_n, noms_n, meta_n = cl.charger_modele(candidat["version"])
        comparaison = cl.comparer_modeles(df, (prep_a, km_a), (prep_n, km_n), noms_a, noms_n)

        # le candidat garde les noms de l'ancien modèle pour les segments appariés
        meta_n.update(noms=comparaison["noms"], silhouette=comparaison["silhouette_nouveau"])
        chemin = cl.MODELES / f"segments_{candidat['version']}.json"
        chemin.write_text(json.dumps(meta_n, ensure_ascii=False, indent=2), encoding="utf-8")

        print(json.dumps(comparaison, ensure_ascii=False, indent=2))
        return {**candidat, **comparaison}

    @task.branch
    def choisir(resultat):
        import clustering as cl
        publier_, raison = cl.decider(resultat)
        print(f"décision : {'publier' if publier_ else 'garder l ancien'} ({raison})")
        return "publier" if publier_ else "garder_ancien"

    @task
    def publier(resultat):
        import clustering as cl
        _, raison = cl.decider(resultat)
        conn = _connexion()
        try:
            with cl.verrouiller_modeles(conn):     # pas d'attribution pendant la bascule
                prep, kmeans, noms, _ = cl.charger_modele(resultat["version"])
                df = cl.lire_indicateurs(conn)
                segments = cl.attribuer_segments(df, prep, kmeans, noms)
                bilan = cl.enregistrer_segments(conn, segments, resultat["version"])
                cl.historiser(conn, resultat["version"], resultat["date"], resultat["k"],
                              resultat["active"], resultat, True, raison)
        finally:
            conn.close()
        print(f"modèle {resultat['version']} publié : {bilan}")

    @task
    def garder_ancien(resultat):
        import clustering as cl
        _, raison = cl.decider(resultat)
        conn = _connexion()
        try:
            cl.historiser(conn, resultat["version"], resultat["date"], resultat["k"],
                          resultat["active"], resultat, False, raison)
        finally:
            conn.close()
        log.warning("ALERTE réentraînement : modèle %s refusé (%s), le modèle %s reste actif",
                    resultat["version"], raison, resultat["active"])

    resultat = comparer(entrainer_candidat())
    choisir(resultat) >> [publier(resultat), garder_ancien(resultat)]


olist_reentrainement()
