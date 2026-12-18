from pymongo.asynchronous.mongo_client import AsyncMongoClient

from app.settings import settings

client = AsyncMongoClient(
    settings.mongodb_uri,
    serverSelectionTimeoutMS=5000,
    appname="email-drafter",
)
database = client[settings.mongodb_db]

tenants = database[settings.mongodb_tenants_collection]
templates = database[settings.mongodb_templates_collection]
tools = database[settings.mongodb_tools_collection]
runs = database[settings.mongodb_runs_collection]


async def ensure_indexes() -> None:
    await tenants.create_index("namespace", unique=True)
    await templates.create_index(
        [("namespace", 1), ("template_id", 1)], unique=True
    )
    await tools.create_index([("namespace", 1), ("name", 1)], unique=True)
    await runs.create_index("run_id", unique=True)
    await runs.create_index([("namespace", 1), ("created_at", -1)])
    await runs.create_index([("namespace", 1), ("message_id", 1)])


async def save_run(run: dict) -> None:
    await runs.insert_one(run)


async def close() -> None:
    await client.close()
