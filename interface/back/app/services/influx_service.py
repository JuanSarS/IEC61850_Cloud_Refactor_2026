from influxdb_client import InfluxDBClient


class InfluxService:
    def __init__(self, url: str, token: str, org: str, bucket: str, timeout_ms: int) -> None:
        self.url = url
        self.org = org
        self.bucket = bucket
        self.client = InfluxDBClient(url=url, token=token, org=org, timeout=timeout_ms)
        self.query_api = self.client.query_api()

    def ping(self) -> bool:
        return bool(self.client.ping())

    def query_stream(self, flux: str):
        return self.query_api.query_stream(query=flux, org=self.org)

    def close(self) -> None:
        self.client.close()
