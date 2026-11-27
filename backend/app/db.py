from pymongo import MongoClient
from pymongo.errors import PyMongoError
from .config import settings

_client = None
_collection = None

def jobs_collection():
    global _client, _collection
    if _collection is None:
        try:
            _client = MongoClient(settings.mongodb_url, serverSelectionTimeoutMS=1200)
            _client.admin.command("ping")
            _collection = _client[settings.mongodb_database]["jobs"]
        except PyMongoError:
            _client = None
            _collection = None
    return _collection

def save_job(job: dict):
    col = jobs_collection()
    if col is not None:
        col.update_one({"id": job["id"]}, {"$set": job}, upsert=True)

def get_job(job_id: str):
    col = jobs_collection()
    if col is not None:
        return col.find_one({"id": job_id}, {"_id": 0})
    return None


def mongodb_available():
    try:
        col = jobs_collection()
        return col is not None
    except Exception:
        return False
