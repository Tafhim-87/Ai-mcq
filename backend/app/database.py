from motor.motor_asyncio import AsyncIOMotorClient
from app.config import settings

# MongoDB Atlas requires TLS. Server selection timeout for cold starts.
client = AsyncIOMotorClient(
    settings.MONGO_URI,
    tls=True,
    serverSelectionTimeoutMS=10000,
    connectTimeoutMS=10000,
)
db = client[settings.DB_NAME]


def get_db():
    return db