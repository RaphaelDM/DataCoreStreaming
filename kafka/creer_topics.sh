#!/usr/bin/env bash
# À lancer depuis la racine du dépôt sur l'hôte : bash kafka/creer_topics.sh
set -Eeuo pipefail

BOOTSTRAP="kafka1:29092"
KAFKA="/opt/kafka/bin/kafka-topics.sh"
COMPOSE=(docker compose)

echo "Attente du cluster Kafka..."
ready=0
for _ in $(seq 1 60); do
  if "${COMPOSE[@]}" exec -T kafka1 "$KAFKA" --bootstrap-server "$BOOTSTRAP" --list >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [[ "$ready" -ne 1 ]]; then
  echo "ERREUR : le broker Kafka n'est pas disponible après 120 secondes." >&2
  exit 1
fi

create_topic() {
  local topic="$1" partitions="$2"
  "${COMPOSE[@]}" exec -T kafka1 "$KAFKA" \
    --bootstrap-server "$BOOTSTRAP" \
    --create --if-not-exists \
    --topic "$topic" --partitions "$partitions" --replication-factor 3
  "${COMPOSE[@]}" exec -T kafka1 "$KAFKA" \
    --bootstrap-server "$BOOTSTRAP" \
    --alter --topic "$topic" \
    --config min.insync.replicas=2 \
    --config retention.ms=604800000
}

# Topics de production : noms identiques dans producteur, consommateur et Flink.
create_topic "olist.commandes" 6
create_topic "olist.commandes.dlq" 3
create_topic "olist.commandes.enrichies" 6
create_topic "olist.indicateurs.minute" 3
create_topic "olist.alertes" 3
# Topic dédié aux exercices de clés, offsets, groupes et lag.
create_topic "olist.commandes.test" 6

echo
echo "Topics et réplication :"
"${COMPOSE[@]}" exec -T kafka1 "$KAFKA" --bootstrap-server "$BOOTSTRAP" --describe
