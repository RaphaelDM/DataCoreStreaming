# Kafka et Flink — démarrage et validation

Les commandes ci-dessous sont à lancer depuis la racine `DataCoreStreaming`.

## Démarrage

```bash
docker compose up -d postgres kafka1 kafka2 kafka3 kafka-ui
docker compose ps
docker compose exec kafka1 /opt/kafka/bin/kafka-metadata-quorum.sh --bootstrap-server kafka1:29092 describe --status
bash kafka/creer_topics.sh
docker compose up -d --build boutique ecrivain-csv flink-jobmanager flink-taskmanager
```

Le quorum KRaft doit afficher trois votants et un leader. Les trois brokers annoncent le listener interne `kafkaN:29092`; le listener contrôleur utilise `kafkaN:29093`.

## Interfaces

- Boutique : http://localhost:8000
- Kafka UI : http://localhost:8080
- Flink : http://localhost:8082
- Airflow : http://localhost:8081

## Flink SQL

```bash
docker compose exec flink-jobmanager ./bin/sql-client.sh
```

Puis exécuter `flink/job_temps_reel.sql`. Les trois INSERT sont regroupés dans un `EXECUTE STATEMENT SET` afin de former un seul job Flink et de partager le traitement de la source.

Les tables JDBC nécessitent que les prérequis soient présents :
- `public.client_geo` (créée par `sql/client_geo.sql`) ;\n- `public.geo_code_postal` (créée et alimentée par `sql/etoile.sql`, pour les comptes boutique sans identifiant Olist historique) ;
- `gold.segments_clients` (créée par `sql/etoile.sql`, puis alimentée par `src/clustering.py`).

## Vérifications Kafka

```bash
docker compose exec kafka1 /opt/kafka/bin/kafka-topics.sh --bootstrap-server kafka1:29092 --describe --topic olist.commandes
docker compose exec kafka1 /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server kafka1:29092 --describe --group olist-ecrivain-csv-v1
docker compose logs -f ecrivain-csv
```

## Flux de commande

La boutique publie l'événement `order_validated` dans `olist.commandes`. Elle n'écrit plus le CSV directement. `ecrivain-csv` écrit un fichier temporaire, le synchronise sur disque, le renomme atomiquement, puis valide l'offset Kafka. Le nom de fichier déterministe évite les doublons en cas de relecture. Les messages invalides sont publiés dans `olist.commandes.dlq` avant commit.

## Garantie et limites

Les producteurs attendent `acks=all` avec idempotence. Les topics ont un facteur de réplication 3 et `min.insync.replicas=2`. Une panne de deux brokers rend les écritures impossibles, ce qui est le comportement attendu : mieux vaut refuser une commande que confirmer une écriture non répliquée.

Les sinks Kafka Flink demandent `exactly-once` et utilisent les checkpoints toutes les 10 secondes. Cette garantie dépend de la disponibilité du stockage de checkpoints et du bon fonctionnement des transactions Kafka.

Le listener est volontairement sans TLS ni authentification pour le TP local. Ce n'est pas une configuration de production.

## Ce qui doit être mesuré sur la machine

Les temps de réponse, débits, latences médiane/p99, lag, contre-pression Flink, taille/durée des checkpoints, saturation et comportement pendant les pannes ne sont pas déductibles du code. Ils doivent être relevés pendant les essais et consignés dans `CARNET.md` et `docs/exercice4.md`. Aucune valeur n'est préremplie sans mesure réelle.
