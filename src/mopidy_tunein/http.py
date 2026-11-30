from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from mopidy import httpclient

if TYPE_CHECKING:
    from mopidy.httpclient import ProxyConfig


def get_httpx_client(
    proxy_config: ProxyConfig,
    user_agent: str,
) -> httpx.Client:
    return httpx.Client(
        proxy=httpclient.format_proxy(proxy_config),
        headers={"user-agent": httpclient.format_user_agent(user_agent)},
        follow_redirects=True,
    )
