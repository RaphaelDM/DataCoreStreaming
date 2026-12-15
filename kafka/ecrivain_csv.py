"""Consommateur idempotent : écrit un CSV atomique avant de valider l'offset."""
import csv
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from confluent_kafka import Consumer, Producer, KafkaError

BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP_SERVERS", "kafka1:29092,kafka2:29092,kafka3:29092")
TOPIC = os.getenv("COMMANDES_TOPIC", "olist.commandes")
DLQ = os.getenv("DLQ_TOPIC", "olist.commandes.dlq")
OUT = Path(os.getenv("DONNEES_ENTRANTES", "/workspace/donnees/entrantes"))
COLUMNS = [
 "order_id","customer_id","customer_unique_id","customer_zip_code_prefix","customer_city","customer_state",
 "order_status","order_purchase_timestamp","order_approved_at","order_delivered_carrier_date",
 "order_delivered_customer_date","order_estimated_delivery_date","order_item_id","product_id","seller_id",
 "shipping_limit_date","price","freight_value","payment_sequential","payment_type","payment_installments","payment_value"
]

def rows_from_event(e):
    required = ("event_id","event_type","schema_version","event_time","order_id","customer_id",
                "customer_unique_id","customer_zip_code_prefix","customer_city","customer_state","items",
                "payment_type","payment_installments","total")
    missing = [k for k in required if k not in e]
    if missing:
        raise ValueError(f"champs absents : {missing}")
    if e["event_type"] != "order_validated" or not e["items"]:
        raise ValueError("type d'événement ou liste d'articles invalide")
    created = datetime.fromisoformat(e["event_time"].replace("Z","+00:00")).astimezone(timezone.utc)
    estimate = created + __import__("datetime").timedelta(days=14)
    limit = created + __import__("datetime").timedelta(days=7)
    result = []
    for i, item in enumerate(e["items"], 1):
        result.append({
            "order_id": e["order_id"], "customer_id": e["customer_id"],
            "customer_unique_id": e["customer_unique_id"],
            "customer_zip_code_prefix": e["customer_zip_code_prefix"],
            "customer_city": e["customer_city"], "customer_state": e["customer_state"],
            "order_status": "processing", "order_purchase_timestamp": created.isoformat(),
            "order_approved_at": created.isoformat(), "order_delivered_carrier_date": "",
            "order_delivered_customer_date": "", "order_estimated_delivery_date": estimate.isoformat(),
            "order_item_id": i, "product_id": item["product_id"], "seller_id": item["seller_id"],
            "shipping_limit_date": limit.isoformat(), "price": f'{float(item["price"]):.2f}',
            "freight_value": f'{float(item["freight"]):.2f}', "payment_sequential": 1,
            "payment_type": e["payment_type"], "payment_installments": e["payment_installments"],
            "payment_value": f'{float(e["total"]):.2f}'
        })
    return result, created

def write_once(event):
    rows, created = rows_from_event(event)
    OUT.mkdir(parents=True, exist_ok=True)
    name = f"commande_{created:%Y%m%dT%H%M%SZ}_{event['order_id']}.csv"
    final = OUT / name
    # Le nom déterministe empêche les doublons lors d'une relecture après panne.
    if final.exists():
        return name
    temp = OUT / f".{name}.{os.getpid()}.tmp"
    try:
        with temp.open("x", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=COLUMNS)
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, final)
    finally:
        if temp.exists():
            temp.unlink()
    return name

def main():
    consumer = Consumer({
        "bootstrap.servers": BOOTSTRAP, "group.id": "olist-ecrivain-csv-v1",
        "auto.offset.reset": "earliest", "enable.auto.commit": False,
        "isolation.level": "read_committed"
    })
    producer = Producer({"bootstrap.servers": BOOTSTRAP, "acks": "all", "enable.idempotence": True})
    consumer.subscribe([TOPIC])
    try:
        while True:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                if msg.error().code() == KafkaError._PARTITION_EOF:
                    continue
                raise RuntimeError(msg.error())
            try:
                event = json.loads(msg.value().decode("utf-8"))
                write_once(event)
            except Exception as exc:
                # DLQ confirmée avant commit : un message invalide ne bloque pas la partition.
                producer.produce(DLQ, key=msg.key(), value=json.dumps({
                    "source_topic": msg.topic(), "partition": msg.partition(),
                    "offset": msg.offset(), "key": msg.key().decode() if msg.key() else None,
                    "error": str(exc), "raw": msg.value().decode("utf-8", "replace")
                }).encode("utf-8"))
                if producer.flush(15):
                    raise RuntimeError("Impossible de publier le message dans la DLQ")
            consumer.commit(message=msg, asynchronous=False)
    finally:
        consumer.close()
        producer.flush(10)

if __name__ == "__main__":
    main()
