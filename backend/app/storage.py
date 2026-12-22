import os
from contextlib import contextmanager

from azure.identity import ClientSecretCredential, DefaultAzureCredential
from azure.storage.filedatalake import DataLakeServiceClient

from .config import required


@contextmanager
def open_storage():
    auth = [os.getenv(f"AZURE_ADLS_{name}") for name in ("TENANT_ID", "CLIENT_ID", "CLIENT_SECRET")]
    if any(auth) and not all(auth):
        raise RuntimeError("Set all three AZURE_ADLS service principal values, or use Azure identity")
    credential = ClientSecretCredential(*auth) if all(auth) else DefaultAzureCredential()
    with (
        credential,
        DataLakeServiceClient(
            account_url=required("AZURE_ADLS_STORAGE_URL"),
            credential=credential,
            connection_timeout=5,
            read_timeout=30,
            retry_total=2,
            max_single_get_size=4 * 1024 * 1024,
        ) as service,
    ):
        yield service.get_file_system_client(os.getenv("AZURE_ADLS_CONTAINER", "ragdocs"))
