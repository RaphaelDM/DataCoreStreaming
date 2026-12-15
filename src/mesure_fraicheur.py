"""Étape 6 : combien de temps une commande met-elle à apparaître sur le dashboard ?

Usage (depuis le conteneur jupyter, pendant que le robot tourne à 10 commandes/min) :
    python src/robot_clients.py --base-url http://boutique:8000 --clients 5 \
        --orders-per-minute 10 --duration-minutes 3 &
    python src/mesure_fraicheur.py --minutes 9

1. Observation : chaque seconde, pour chaque commande passée depuis le lancement, on note
   le premier instant où elle est visible dans silver (ingestion) puis dans gold.commandes,
   la table que lit le dashboard (« 20 dernières commandes »). Horloge : celle de PostgreSQL.
2. Décomposition du délai, avec les métadonnées d'Airflow (base « airflow ») :
   clic « Commander » (boutique.orders.created_at)
     → fichier CSV publié (date du fichier rangé dans traitees/)
     → passage planifié de l'ingestion (toutes les 2 min)
     → démarrage de la tâche traiter_fichier de ce fichier
     → fin de la tâche (lecture, nettoyage, chargement dans silver)
     → démarrage du DAG olist_indicateurs_segments (déclenché par l'asset)
     → commande visible dans gold.commandes, donc sur le dashboard.
"""
import argparse
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import psycopg2

DSN = os.environ.get("DATABASE_URL", "postgresql://olist:olist@postgres:5432/olist").replace(
    "postgresql+psycopg2://", "postgresql://", 1)
DSN_AIRFLOW = DSN.rsplit("/", 1)[0] + "/airflow"
TRAITEES = Path(os.environ.get("DONNEES", "/workspace/donnees")) / "traitees"


def observer(conn, debut, minutes, attente_fin):
    """Premier instant de visibilité dans silver et dans gold pour chaque commande."""
    vus = {}
    fin = time.time() + minutes * 60
    while True:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT o.order_id, o.created_at, o.csv_filename,
                       s.order_id IS NOT NULL, g.order_id IS NOT NULL, clock_timestamp()
                FROM boutique.orders o
                LEFT JOIN silver.commandes s USING (order_id)
                LEFT JOIN gold.commandes g USING (order_id)
                WHERE o.created_at >= %s""", (debut,))
            for oid, cree, fichier, en_silver, en_gold, maintenant in cur.fetchall():
                v = vus.setdefault(oid, {"order_id": oid, "clic": cree, "fichier": fichier,
                                         "silver": None, "gold": None})
                if en_silver and v["silver"] is None:
                    v["silver"] = maintenant
                if en_gold and v["gold"] is None:
                    v["gold"] = maintenant
        conn.rollback()
        en_attente = [v for v in vus.values() if v["gold"] is None]
        if time.time() > fin and (not en_attente or time.time() > fin + attente_fin):
            return pd.DataFrame(vus.values())
        time.sleep(1)


def metadonnees_airflow(fichiers):
    """Tâche traiter_fichier de chaque fichier, son passage, et le DAG 3 qui a suivi."""
    with psycopg2.connect(DSN_AIRFLOW) as conn:
        taches = pd.read_sql("""
            SELECT ti.rendered_map_index AS fichier, r.run_after AS passage,
                   ti.start_date AS tache_debut, ti.end_date AS tache_fin
            FROM task_instance ti
            JOIN dag_run r ON r.dag_id = ti.dag_id AND r.run_id = ti.run_id
            WHERE ti.dag_id = 'olist_ingestion_commandes' AND ti.task_id = 'traiter_fichier'
              AND ti.state = 'success' AND ti.rendered_map_index = ANY(%(f)s)""",
                             conn, params={"f": list(fichiers)})
        dag3 = pd.read_sql("""
            SELECT start_date AS dag3_debut, end_date AS dag3_fin FROM dag_run
            WHERE dag_id = 'olist_indicateurs_segments' AND run_type = 'asset_triggered'
              AND start_date IS NOT NULL ORDER BY start_date""", conn)
    return taches, dag3


def date_fichier(fichier):
    trouves = list(TRAITEES.glob(f"*/{fichier}"))
    if not trouves:
        return pd.NaT
    return pd.Timestamp(trouves[0].stat().st_mtime, unit="s", tz="UTC")


def decomposer(obs):
    taches, dag3 = metadonnees_airflow(obs["fichier"])
    d = obs.merge(taches, on="fichier", how="left")
    for col in ["clic", "silver", "gold", "passage", "tache_debut", "tache_fin"]:
        d[col] = pd.to_datetime(d[col], utc=True)
    d["csv"] = d["fichier"].map(date_fichier)
    # le DAG 3 qui a intégré la commande : le dernier démarré avant son arrivée dans gold
    dag3 = dag3.apply(pd.to_datetime, utc=True)
    d = d.sort_values("gold")
    d = pd.merge_asof(d, dag3.sort_values("dag3_debut"), left_on="gold", right_on="dag3_debut",
                      direction="backward")

    def secondes(fin, debut):
        return (d[fin] - d[debut]).dt.total_seconds()

    parties = pd.DataFrame({
        "1. écriture du CSV": secondes("csv", "clic"),
        "2. attente du passage planifié": secondes("passage", "csv"),
        "3. démarrage de la tâche": secondes("tache_debut", "passage"),
        "4. nettoyage + chargement silver": secondes("tache_fin", "tache_debut"),
        "5. attente du DAG 3 (asset)": secondes("dag3_debut", "tache_fin"),
        "6. DAG 3 jusqu'à gold": secondes("gold", "dag3_debut"),
        "total : clic → dashboard": secondes("gold", "clic"),
    })
    return d, parties


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=float, default=9, help="durée d'observation")
    parser.add_argument("--attente-fin", type=float, default=300,
                        help="secondes max pour voir arriver les dernières commandes")
    args = parser.parse_args()

    debut = datetime.now(timezone.utc)
    print(f"observation depuis {debut:%H:%M:%S} UTC pendant {args.minutes} min…")
    with psycopg2.connect(DSN) as conn:
        obs = observer(conn, debut, args.minutes, args.attente_fin)
    obs = obs.dropna(subset=["gold"])
    if obs.empty:
        print("aucune commande arrivée dans gold")
        return
    detail, parties = decomposer(obs)

    print(f"\n{len(obs)} commandes mesurées")
    resume = parties.agg(["mean", "min", "max"]).T.round(1)
    resume.columns = ["moyenne (s)", "min (s)", "max (s)"]
    print(resume.to_string())
    sortie = Path(os.environ.get("DONNEES", "/workspace/donnees")) / "mesure_fraicheur.csv"
    pd.concat([detail.reset_index(drop=True), parties.reset_index(drop=True)], axis=1).to_csv(
        sortie, index=False)
    print(f"\ndétail par commande : {sortie}")


if __name__ == "__main__":
    main()
