from copy import deepcopy
import ssl

import pytest

from scripts.dev import resolve_recovery_oidc as route


ISSUER = "https://provider.example/oidc/site"
NAME = "launch-preview-oidc-standby"


@pytest.fixture
def manifest():
    meta = {"name": NAME, "namespace": "identity"}
    labels = {"simlab.formal/component": "oauth2-proxy"}
    pod = {
        "hostAliases": [{"ip": "192.0.2.1", "hostnames": ["provider.example"]}],
        "initContainers": [{"name": "receive", "image": "original-receiver",
                            "env": [{"name": "FORMAL_OIDC_ISSUER", "value": ISSUER}]}],
        "containers": [{"name": "oauth2-proxy", "image": "original-proxy", "args": ["--oidc-issuer-url=" + ISSUER]}],
    }
    policy = {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress", "Egress"],
              "egress": [{"ports": [{"protocol": "TCP", "port": 443}], "to": [{"ipBlock": {"cidr": "192.0.2.1/32"}}]}]}
    return {"items": [
        {"kind": "StatefulSet", "metadata": meta, "spec": {"template": {"metadata": {"labels": labels}, "spec": pod}}},
        {"kind": "NetworkPolicy", "metadata": meta, "spec": policy},
    ]}


def test_changed_ip_requires_verified_discovery_before_updating_both_fields(monkeypatch, manifest):
    def verify(issuer, ip):
        assert issuer == ISSUER
        if ip == "192.0.2.1":
            raise ssl.SSLCertVerificationError("Former address now serves another host")
        assert ip == "192.0.2.2"
        return "verified-leaf"

    monkeypatch.setattr(route.socket, "getaddrinfo", lambda *_: [(None,) * 4 + ((ip, 443),)
                                                               for ip in ["192.0.2.2", "192.0.2.1"]])
    monkeypatch.setattr(route, "discovery", verify)
    expected = deepcopy(manifest)
    alias, block = route.route_fields(expected, ISSUER)
    alias["ip"], block["cidr"] = "192.0.2.2", "192.0.2.2/32"
    assert route.resolve(manifest, ISSUER)["certificateSha256"] == "verified-leaf"
    assert manifest == expected


def test_failed_site_local_discovery_keeps_archived_fields(monkeypatch, manifest):
    def reject(*_):
        raise ValueError("Issuer mismatch")

    monkeypatch.setattr(route, "discovery", reject)
    before = deepcopy(manifest)
    with pytest.raises(ValueError, match="No address passed"):
        route.resolve(manifest, ISSUER, "192.0.2.8")
    assert manifest == before


def test_render_rejects_wider_policy_or_different_enrollment(manifest):
    with pytest.raises(ValueError, match="do not match"):
        route.resolve(manifest, ISSUER + "/other")
    rule = manifest["items"][1]["spec"]["egress"][0]
    rule["to"][0]["ipBlock"]["cidr"] = "192.0.2.0/24"
    with pytest.raises(ValueError, match="do not match"):
        route.resolve(manifest, ISSUER)
