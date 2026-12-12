from motor.motor_asyncio import AsyncIOMotorClient
from app.config import settings

_use_tls = (
    settings.MONGO_URI.startswith("mongodb+srv://")
    or "mongodb.net" in settings.MONGO_URI
    or "tls=true" in settings.MONGO_URI.lower()
)

# MongoDB Atlas requires TLS. Server selection timeout for cold starts.
client = AsyncIOMotorClient(
    settings.MONGO_URI,
    tls=_use_tls,
    serverSelectionTimeoutMS=10000,
    connectTimeoutMS=10000,
)
db = client[settings.DB_NAME]


def get_db():
    return db