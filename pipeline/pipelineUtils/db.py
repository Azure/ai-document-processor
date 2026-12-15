# backendUtils/db.py
import os
import logging
import json
from azure.cosmos import CosmosClient, PartitionKey, exceptions
from azure.identity import DefaultAzureCredential
from datetime import datetime
from threading import Lock
import uuid
# Set up logging
logging.basicConfig(level=logging.INFO)

from configuration import Configuration
config = Configuration()

# Retrieve Cosmos DB settings from environment variables
COSMOS_DB_URI = config.get_value("COSMOS_DB_URI")
COSMOS_DB_DATABASE = config.get_value("COSMOS_DB_DATABASE_NAME")
COSMOS_DB_CONVERSATION_CONTAINER = config.get_value("COSMOS_DB_CONVERSATION_HISTORY_CONTAINER")

_client = None
_client_lock = Lock()


def _get_cosmos_client():
    global _client
    # Initialize once per worker, including concurrent activity threads. A failed
    # constructor leaves the cache empty so the next activity can try again.
    with _client_lock:
        if _client is None:
            _client = CosmosClient(COSMOS_DB_URI, credential=config.credential)
        return _client


def save_chat_message(conversation_id: str, role: str, content: str, usage: dict = None):
    client = _get_cosmos_client()
    db = client.get_database_client(COSMOS_DB_DATABASE)
    container = db.get_container_client(COSMOS_DB_CONVERSATION_CONTAINER)

    item = {
        "id": str(uuid.uuid4()),
        "conversationId": conversation_id,
        "role": role,
        "content": content,
        "timestamp": datetime.utcnow().isoformat() + "Z"
    }
    if usage:
        item.update({
            "promptTokens": usage.get("prompt_tokens"),
            "completionTokens": usage.get("completion_tokens"),
            "totalTokens": usage.get("total_tokens"),
            "model": usage.get("model")
        })

    return container.create_item(body=item)