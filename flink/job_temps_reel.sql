-- À exécuter dans le SQL Client Flink (docker compose exec flink-jobmanager ./bin/sql-client.sh).
-- Schéma événementiel versionné : timestamps UTC, commande par événement.
SET 'execution.checkpointing.interval' = '10s';
SET 'execution.checkpointing.mode' = 'EXACTLY_ONCE';
SET 'parallelism.default' = '2';
SET 'table.exec.state.ttl' = '1 h';
SET 'table.exec.sink.not-null-enforcer' = 'DROP';

CREATE TABLE commandes_source (
  event_id STRING,
  event_type STRING,
  schema_version INT,
  event_time TIMESTAMP_LTZ(3),
  order_id STRING,
  customer_id STRING,
  customer_unique_id STRING,
  customer_zip_code_prefix STRING,
  customer_city STRING,
  customer_state STRING,
  items ARRAY<ROW<product_id STRING, seller_id STRING, price DECIMAL(12,2), freight DECIMAL(12,2)>>,
  payment_type STRING,
  payment_installments INT,
  total DECIMAL(12,2),
  event_ts AS event_time,
  WATERMARK FOR event_ts AS event_ts - INTERVAL '30' SECOND
) WITH (
  'connector' = 'kafka',
  'topic' = 'olist.commandes',
  'properties.bootstrap.servers' = 'kafka1:29092,kafka2:29092,kafka3:29092',
  'properties.group.id' = 'flink-olist-realtime-v1',
  'scan.startup.mode' = 'earliest-offset',
  'format' = 'json',
  'json.timestamp-format.standard' = 'ISO-8601'
);

-- Tables JDBC de consultation. Le cache évite de solliciter PostgreSQL à chaque commande.
CREATE TABLE client_geo_lookup (
  customer_id STRING,
  latitude DECIMAL(9,6),
  longitude DECIMAL(9,6),
  PRIMARY KEY (customer_id) NOT ENFORCED
) WITH (
  'connector' = 'jdbc',
  'url' = 'jdbc:postgresql://postgres:5432/olist',
  'table-name' = 'public.client_geo',
  'username' = 'olist',
  'password' = 'olist',
  'lookup.cache' = 'PARTIAL',
  'lookup.partial-cache.expire-after-write' = '5 min',
  'lookup.partial-cache.max-rows' = '10000'
);

CREATE TABLE geo_postal_lookup (
  customer_zip_code_prefix STRING,
  latitude DECIMAL(9,6),
  longitude DECIMAL(9,6),
  PRIMARY KEY (customer_zip_code_prefix) NOT ENFORCED
) WITH (
  'connector' = 'jdbc',
  'url' = 'jdbc:postgresql://postgres:5432/olist',
  'table-name' = 'public.geo_code_postal',
  'username' = 'olist',
  'password' = 'olist',
  'lookup.cache' = 'PARTIAL',
  'lookup.partial-cache.expire-after-write' = '5 min',
  'lookup.partial-cache.max-rows' = '10000'
);

CREATE TABLE segments_lookup (
  customer_unique_id STRING,
  segment STRING,
  PRIMARY KEY (customer_unique_id) NOT ENFORCED
) WITH (
  'connector' = 'jdbc',
  'url' = 'jdbc:postgresql://postgres:5432/olist',
  'table-name' = 'gold.segments_clients',
  'username' = 'olist',
  'password' = 'olist',
  'lookup.cache' = 'PARTIAL',
  'lookup.partial-cache.expire-after-write' = '5 min',
  'lookup.partial-cache.max-rows' = '10000'
);

CREATE TABLE commandes_enrichies (
  order_id STRING,
  event_time TIMESTAMP_LTZ(3),
  customer_unique_id STRING,
  customer_state STRING,
  segment STRING,
  latitude DECIMAL(9,6),
  longitude DECIMAL(9,6),
  total DECIMAL(12,2)
) WITH (
  'connector' = 'kafka',
  'topic' = 'olist.commandes.enrichies',
  'properties.bootstrap.servers' = 'kafka1:29092,kafka2:29092,kafka3:29092',
  'sink.delivery-guarantee' = 'exactly-once',
  'sink.transactional-id-prefix' = 'flink-olist-enrichies',
  'format' = 'json',
  'json.timestamp-format.standard' = 'ISO-8601'
);

CREATE TEMPORARY VIEW commandes_enrichies_vue AS
SELECT c.order_id, c.event_ts AS event_time, c.customer_unique_id, c.customer_state,
       COALESCE(s.segment, 'nouveau_client') AS segment,
       COALESCE(g.latitude, z.latitude) AS latitude,
       COALESCE(g.longitude, z.longitude) AS longitude,
       c.total
FROM commandes_source AS c
LEFT JOIN client_geo_lookup FOR SYSTEM_TIME AS OF c.event_ts AS g
  ON c.customer_id = g.customer_id
LEFT JOIN geo_postal_lookup FOR SYSTEM_TIME AS OF c.event_ts AS z
  ON c.customer_zip_code_prefix = z.customer_zip_code_prefix
LEFT JOIN segments_lookup FOR SYSTEM_TIME AS OF c.event_ts AS s
  ON c.customer_unique_id = s.customer_unique_id
WHERE c.event_type = 'order_validated';

CREATE TABLE indicateurs_minute (
  window_start TIMESTAMP_LTZ(3),
  window_end TIMESTAMP_LTZ(3),
  customer_state STRING,
  segment STRING,
  nb_commandes BIGINT,
  chiffre_affaires DECIMAL(18,2),
  panier_moyen DECIMAL(18,2)
) WITH (
  'connector' = 'kafka',
  'topic' = 'olist.indicateurs.minute',
  'properties.bootstrap.servers' = 'kafka1:29092,kafka2:29092,kafka3:29092',
  'sink.delivery-guarantee' = 'exactly-once',
  'sink.transactional-id-prefix' = 'flink-olist-indicateurs',
  'format' = 'json',
  'json.timestamp-format.standard' = 'ISO-8601'
);

CREATE TABLE alertes_commandes (
  event_id STRING,
  order_id STRING,
  event_time TIMESTAMP_LTZ(3),
  total DECIMAL(12,2),
  customer_state STRING,
  raison STRING
) WITH (
  'connector' = 'kafka',
  'topic' = 'olist.alertes',
  'properties.bootstrap.servers' = 'kafka1:29092,kafka2:29092,kafka3:29092',
  'sink.delivery-guarantee' = 'exactly-once',
  'sink.transactional-id-prefix' = 'flink-olist-alertes',
  'format' = 'json',
  'json.timestamp-format.standard' = 'ISO-8601'
);

EXECUTE STATEMENT SET
BEGIN
INSERT INTO commandes_enrichies
SELECT order_id, event_time, customer_unique_id, customer_state,
       segment, latitude, longitude, total
FROM commandes_enrichies_vue;



INSERT INTO indicateurs_minute
SELECT window_start, window_end, customer_state, segment,
       COUNT(*) AS nb_commandes, SUM(total) AS chiffre_affaires,
       AVG(total) AS panier_moyen
FROM TABLE(
  TUMBLE(TABLE commandes_enrichies_vue, DESCRIPTOR(event_time), INTERVAL '1' MINUTE)
)
GROUP BY window_start, window_end, customer_state, segment;



-- Seuil pédagogique explicite ; à remplacer par le 99e centile historique calculé
-- dans PostgreSQL puis injecté dans la configuration du job.
INSERT INTO alertes_commandes
SELECT event_id, order_id, event_ts, total, customer_state,
       'montant_superieur_a_1000_R$'
FROM commandes_source
WHERE event_type = 'order_validated' AND total > 1000;
END;
