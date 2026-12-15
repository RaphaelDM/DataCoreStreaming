"""Publication des commandes validées dans Kafka (source événementielle unique)."""
import uuid
from datetime import timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from boutique.db import connection
from kafka.producteur import publier_commande as publier_evenement


def montant(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def publier_commande(order_id: str, account: dict, items: list[dict], payment_type: str,
                     installments: int, total: Decimal, created_at) -> str:
    """Publie un événement versionné ; lève une exception si Kafka ne confirme pas."""
    created_utc = created_at.astimezone(timezone.utc)
    # Réutilise l'identifiant Olist du client quand il existe : client_geo est
    # indexée par customer_id, pas par customer_unique_id.
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT customer_id FROM silver.clients
                   WHERE customer_unique_id = %s
                   ORDER BY customer_id LIMIT 1""",
                (account["customer_unique_id"],),
            )
            row = cur.fetchone()
    customer_id = row[0].strip() if row else uuid.uuid5(
        uuid.NAMESPACE_URL, f"datacore:{account['customer_unique_id']}"
    ).hex
    event = {
        "event_id": uuid.uuid4().hex,
        "event_type": "order_validated",
        "schema_version": 1,
        "event_time": created_utc.isoformat().replace("+00:00", "Z"),
        "order_id": order_id,
        "customer_id": customer_id,
        "customer_unique_id": account["customer_unique_id"],
        "customer_zip_code_prefix": account["postal_code"],
        "customer_city": account["city"],
        "customer_state": account["state"],
        "items": [
            {
                "product_id": item["product_id"],
                "seller_id": item["seller_id"],
                "price": str(montant(item["price"])),
                "freight": str(montant(item["freight"])),
            }
            for item in items
        ],
        "payment_type": payment_type,
        "payment_installments": installments,
        "total": str(montant(total)),
    }
    publier_evenement(event)
    return f"commande_{created_utc:%Y%m%dT%H%M%SZ}_{order_id}.csv"
