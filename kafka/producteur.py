"""Publication synchrone d'une commande : pas de confirmation client avant ack Kafka."""
import json
import os
import socket
import time
from confluent_kafka import Producer

BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka1:29092,kafka2:29092,kafka3:29092")
TOPIC = os.getenv("COMMANDES_TOPIC", "olist.commandes")
_producer = None

def _get_producer():
    global _producer
    if _producer is None:
        _producer = Producer({
            "bootstrap.servers": BOOTSTRAP,
            "client.id": f"boutique-{socket.gethostname()}",
            "acks": "all",
            "enable.idempotence": True,
            "retries": 10,
            "max.in.flight.requests.per.connection": 5,
            "compression.type": "lz4",
            "linger.ms": 20,
            "delivery.timeout.ms": 30000,
        })
    return _producer

def publier_commande(event: dict, timeout: float = 30.0) -> None:
    """Lève une exception si Kafka ne confirme pas la publication."""
    erreur = []
    payload = json.dumps(event, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    def callback(err, msg):
        if err:
            erreur.append(str(err))
    producer = _get_producer()
    producer.produce(TOPIC, key=event["order_id"], value=payload, on_delivery=callback)
    restant = producer.flush(timeout)
    if restant or erreur:
        raise RuntimeError(f"Commande non confirmée par Kafka (messages en attente={restant}) : {erreur}")
