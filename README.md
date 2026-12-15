# DataCoreStreaming

Plateforme Olist : boutique FastAPI, PostgreSQL, pipeline Bronze/Silver/Gold, Airflow, Kafka (KRaft 3 brokers) et Flink.

## Préparation

1. Copier `.env.example` vers `.env`, puis définir un `SESSION_SECRET` aléatoire et un mot de passe administrateur d'au moins 12 caractères.
2. Démarrer PostgreSQL : `docker compose up -d postgres`.
3. Charger les coordonnées pédagogiques : `docker compose exec -T postgres psql -U olist -d olist < sql/client_geo.sql` (ce sont des coordonnées estimées, pas des positions GPS réelles).
4. Produire les Parquet et charger PostgreSQL :
   ```bash
   docker compose exec jupyter python src/pipeline.py
   docker compose exec jupyter python src/chargement.py
   docker compose exec jupyter python src/clustering.py
   ```
6. Démarrer l'ensemble : `docker compose up -d --build`.
7. Créer les topics : `bash kafka/creer_topics.sh`.

Pour Kafka/Flink, suivre [KAFKA_FLINK.md](KAFKA_FLINK.md). Pour les choix de conception du streaming, lire [docs/exercice3.md](docs/exercice3.md).

## Services

- Boutique : http://localhost:8000
- Kafka UI : http://localhost:8080
- Airflow : http://localhost:8081
- Flink : http://localhost:8082
- Jupyter : http://localhost:8888

## Architecture événementielle

La boutique publie les commandes validées dans `olist.commandes` avec `acks=all` et idempotence. Elle n'écrit plus directement de CSV. Le service `ecrivain-csv` écrit atomiquement les fichiers dans `donnees/entrantes/`, puis commit l'offset Kafka. Airflow ingère ensuite les fichiers vers Silver. Flink enrichit les événements, calcule les fenêtres d'une minute et publie les résultats ; le dashboard admin les reçoit par SSE.

## Tests

Depuis un environnement avec les dépendances du projet installées : `pytest -q`.
Les mesures de performance et les essais de panne doivent être réalisés sur la machine Docker cible et consignés dans `CARNET.md` / `docs/exercice4.md`.
