"""Minimal RabbitMQ publisher. Events go to the durable 'bank.events' queue and
carry the correlation ID as a message header."""
import json
import os

from common import correlation_id_var, log_event

RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://bank:bank@rabbitmq:5672/")
QUEUE = "bank.events"


def publish(event: dict) -> bool:
    try:
        import pika
        params = pika.URLParameters(RABBITMQ_URL)
        params.socket_timeout = 3
        params.blocked_connection_timeout = 3
        conn = pika.BlockingConnection(params)
        ch = conn.channel()
        ch.queue_declare(queue=QUEUE, durable=True)
        ch.basic_publish(
            exchange="", routing_key=QUEUE, body=json.dumps(event, default=str),
            properties=pika.BasicProperties(delivery_mode=2, content_type="application/json",
                                            headers={"correlation_id": correlation_id_var.get()}),
        )
        conn.close()
        log_event("event published", event_type=event.get("event_type"))
        return True
    except Exception as exc:
        log_event("event publish failed", event_type=event.get("event_type"), error=repr(exc))
        return False
