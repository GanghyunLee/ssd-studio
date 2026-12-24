"""Load the shared Studio network policy and adapt it to native database connections."""

import httpx2
from agent_network import NetworkSettings, default_settings_path, load_network_settings
from agent_network.http import _matches

from ssd_studio.services.db_models import DbNetwork, DbSourceInput


def settings() -> NetworkSettings:
    return load_network_settings(default_settings_path(), NetworkSettings())


def db_network(source: DbSourceInput) -> DbNetwork:
    policy = settings()
    routes = policy.proxy_routes()
    # HTTP CONNECT uses the DB address as the destination. Match port-aware
    # exclusions with the same rule implementation used by the HTTP transport.
    scheme = "https" if source.tls else "http"
    target = httpx2.URL(scheme=scheme, host=source.host, port=source.port)
    proxy = (routes.https or routes.http) if source.tls else (routes.http or routes.https)
    if any(_matches(target, rule) for rule in routes.bypass):
        proxy = None
    return DbNetwork(proxy=proxy, ssl_context=policy.ssl_context())
