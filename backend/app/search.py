import asyncio
from uuid import UUID

import httpx

MEDICINES_SCHEMA = {
    "name": "medicines",
    "fields": [
        {"name": "tenant_id", "type": "string", "facet": True},
        {"name": "brand_name", "type": "string"},
        {"name": "generic_name", "type": "string", "optional": True},
        {"name": "barcode", "type": "string", "optional": True},
        {"name": "item_code", "type": "string", "optional": True},
        {"name": "total_stock", "type": "int64"},
        {"name": "nearest_expiry", "type": "int64", "optional": True},
        {"name": "min_sale_rate", "type": "float", "optional": True},
        {"name": "cf_.*", "type": "auto", "optional": True},
    ],
}


class TypesenseClient:
    def __init__(self, http: httpx.AsyncClient):
        self._http = http

    async def initialize(self) -> None:
        for attempt in range(20):
            try:
                response = await self._http.get("/collections/medicines")
                if response.status_code == 404:
                    created = await self._http.post("/collections", json=MEDICINES_SCHEMA)
                    if created.status_code != 409:
                        created.raise_for_status()
                    response = await self._http.get("/collections/medicines")
                response.raise_for_status()
                self._validate_schema(response.json())
                return
            except httpx.HTTPStatusError as error:
                if error.response.status_code < 500 or attempt == 19:
                    raise
            except httpx.TransportError:
                if attempt == 19:
                    raise
            await asyncio.sleep(1)

    @staticmethod
    def _validate_schema(schema: dict) -> None:
        fields = {field["name"]: field for field in schema["fields"]}
        for expected in MEDICINES_SCHEMA["fields"]:
            actual = fields.get(expected["name"], {})
            if any(actual.get(key) != value for key, value in expected.items()):
                raise RuntimeError(f"Incompatible medicines field: {expected['name']}")

    async def healthy(self) -> bool:
        response = await self._http.get("/health")
        response.raise_for_status()
        if response.json().get("ok") is not True:
            return False
        collection = await self._http.get("/collections/medicines")
        collection.raise_for_status()
        return True

    async def search_medicines(self, tenant_id: UUID, query: str) -> dict:
        response = await self._http.get(
            "/collections/medicines/documents/search",
            params={
                "q": query,
                "query_by": "brand_name,generic_name,barcode,item_code",
                "filter_by": f"tenant_id:={UUID(str(tenant_id))}",
            },
        )
        response.raise_for_status()
        return response.json()
