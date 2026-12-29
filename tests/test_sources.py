import hashlib
import unittest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import date

import httpx

from connectors.network import tls_verify
from connectors.policy_search import POLICIES, policy_search
from connectors import gateway_config
from connectors.vendor_gateway import decode_result, vendor_facts, with_gateway
from errors import SourceError


class NetworkTests(unittest.TestCase):
    def test_explicit_runtime_ca_is_used_without_enabling_proxy_environment(self):
        context = MagicMock()
        with patch.dict("os.environ", {"SSL_CERT_FILE": "runtime-ca.pem"}, clear=True), patch(
            "connectors.network.ssl.create_default_context", return_value=context
        ) as create:
            self.assertIs(tls_verify(), context)
        create.assert_called_once_with(cafile="runtime-ca.pem")

    def test_invalid_runtime_ca_does_not_disable_verification(self):
        with patch.dict("os.environ", {"SSL_CERT_FILE": "nonexistent-ca.pem"}, clear=True):
            with self.assertRaises(OSError):
                tls_verify()


class SourceTests(unittest.IsolatedAsyncioTestCase):
    def test_empty_successful_mcp_result_is_empty_history_not_failure(self):
        result = MagicMock(isError=False, structuredContent=None, content=[])
        self.assertEqual(decode_result(result), [])
        result.isError = True
        with self.assertRaises(SourceError):
            decode_result(result)

    async def test_policy_reassembles_every_document_and_rejects_tampering(self):
        credential = MagicMock()
        credential.get_token = AsyncMock(return_value=MagicMock(token="test-token"))

        async def post(url, *, params, json):
            name = json["filter"].split("'")[1]
            text = f"Policy for {name}"
            digest = hashlib.sha256(text.encode()).hexdigest()
            payload = {"value": [
                {"source": name, "ordinal": 0, "chunk_count": 2, "content": text[:5],
                 "sha256": digest, "revision": "revision"},
                {"source": name, "ordinal": 1, "chunk_count": 2, "content": text[5:],
                 "sha256": digest, "revision": "revision"},
            ]}
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.post = AsyncMock(side_effect=post)
        with patch("connectors.policy_search.httpx.AsyncClient", return_value=client):
            result = await policy_search(credential, "https://example.search.windows.net", "test-index")
            self.assertEqual(result, {name: f"Policy for {name}" for name in POLICIES})

            async def corrupt(*args, **kwargs):
                response = await post(*args, **kwargs)
                payload = response.json()
                payload["value"][1]["content"] = "modified"
                return httpx.Response(200, json=payload, request=response.request)

            client.post.side_effect = corrupt
            with self.assertRaises(SourceError):
                await policy_search(credential, "https://example.search.windows.net", "test-index")

    async def test_anonymous_gateway_config_needs_no_scope_and_entra_stays_default(self):
        url = "https://example.invalid/mcp"
        with patch.dict("os.environ", {"TPRM_MCP_URL": url, "TPRM_MCP_AUTH": "anonymous",
                                       "FOUNDRY_AGENT_SESSION_ID": "hosted-session"}, clear=True):
            self.assertEqual(gateway_config(), (url, "", "anonymous"))
        with patch.dict("os.environ", {"TPRM_MCP_URL": url}, clear=True):
            with self.assertRaisesRegex(SourceError, "audience scope"):
                gateway_config()

    async def test_anonymous_gateway_does_not_request_or_send_a_token(self):
        credential = AsyncMock()
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        transport = MagicMock()
        transport.__aenter__ = AsyncMock(return_value=(object(), object(), None))
        transport.__aexit__ = AsyncMock(return_value=None)
        mcp = AsyncMock()
        mcp.__aenter__.return_value = mcp

        async def work(session):
            self.assertIs(session, mcp)
            return "connected"

        with patch("connectors.vendor_gateway.httpx.AsyncClient", return_value=client) as client_factory, patch(
            "connectors.vendor_gateway.streamable_http_client", return_value=transport
        ), patch("connectors.vendor_gateway.ClientSession", return_value=mcp), patch(
            "connectors.vendor_gateway.tls_verify", return_value=True
        ), patch.dict("os.environ", {}, clear=True):
            result = await with_gateway(
                credential, "https://example.invalid/mcp", "", work, auth_mode="anonymous",
            )
        self.assertEqual(result, "connected")
        credential.get_token.assert_not_awaited()
        self.assertEqual(client_factory.call_args.kwargs["headers"], {})
        mcp.initialize.assert_awaited_once()

    async def test_assessment_facts_use_one_vendor_id_for_every_tool(self):
        credential = AsyncMock()
        credential.get_token.return_value.token = "fixture"
        transport = MagicMock()
        transport.__aenter__ = AsyncMock(return_value=(object(), object(), None))
        transport.__aexit__ = AsyncMock(return_value=None)
        mcp = AsyncMock()
        mcp.__aenter__.return_value = mcp
        calls = {
            "get_vendor_profile": {"VendorId": 10, "VendorName": "Example"},
            "get_sla_breaches": [{"BreachId": 42, "VendorId": 10}],
            "get_incident_history": [], "get_prior_assessments": [], "get_spend_history": [],
        }
        mcp.call_tool.side_effect = lambda name, _: MagicMock(isError=False, structuredContent=calls[name])
        with patch("connectors.vendor_gateway.streamable_http_client", return_value=transport), patch(
            "connectors.vendor_gateway.ClientSession", return_value=mcp
        ):
            result = await vendor_facts(
                credential, "https://example.invalid/mcp", "api://example/.default",
                "V10", date(2026, 1, 1),
            )
        self.assertEqual(result["breaches"], calls["get_sla_breaches"])
        self.assertEqual({call.args[1]["vendor_id"] for call in mcp.call_tool.await_args_list}, {10})

    async def test_mcp_defaults_to_entra_and_rejects_missing_scope(self):
        with self.assertRaises(SourceError):
            await vendor_facts(None, "https://example.invalid/mcp", "", "Example", date(2026, 1, 1))
