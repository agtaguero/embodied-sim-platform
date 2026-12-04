from copy import deepcopy
import json
import ssl
import sys

import pytest
import yaml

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


@pytest.mark.parametrize("field,url", [("token_endpoint", "https://token.example/token"),
                                       ("jwks_uri", "http://provider.example/keys"),
                                       ("jwks_uri", "https://user@provider.example/keys"),
                                       ("token_endpoint", "https://provider.example:444/token")])
def test_discovery_requires_the_original_route_for_exchange_and_signing_keys(monkeypatch, field, url):
    issuer = {"issuer": ISSUER, "authorization_endpoint": ISSUER + "/authorization",
              "token_endpoint": ISSUER + "/token", "jwks_uri": "https://provider.example/certs"}
    paths = []
    def fetch(location, path, address):
        assert location.hostname == "provider.example" and address == "192.0.2.1"
        paths.append(path)
        return ({"keys": [{"kty": "RSA"}]} if path == "/certs" else issuer), "certificate"
    monkeypatch.setattr(route, "_public_json", fetch)
    assert route.discovery(ISSUER, "192.0.2.1") == "certificate"
    assert paths == ["/oidc/site/.well-known/openid-configuration", "/certs"]
    issuer[field] = url
    with pytest.raises(ValueError, match=field):
        route.discovery(ISSUER, "192.0.2.1")


def test_yaml_and_json_enrollments_replace_output_only_after_verification(tmp_path, monkeypatch, manifest):
    manifest.update(kind="List", apiVersion="v1")
    manifest["items"].insert(0, {"kind": "ConfigMap", "metadata": {"name": "settings"}, "data": {"a": "0123"}})
    source = tmp_path / "enrolled.yaml"
    output = tmp_path / "restored.json"
    output.write_text("previous render")
    monkeypatch.setattr(sys, "argv", ["render", str(source), "--output", str(output), "--issuer", ISSUER])
    monkeypatch.setattr(route, "resolve", lambda *args: (_ for _ in ()).throw(ValueError("invalid route")))
    source.write_text(yaml.safe_dump_all(manifest["items"], explicit_start=True))
    with pytest.raises(ValueError, match="invalid route"):
        route.main()
    assert output.read_text() == "previous render"
    monkeypatch.setattr(route, "resolve", lambda *args: None)
    route.main()
    assert json.loads(output.read_text()) == manifest and output.stat().st_mode & 0o777 == 0o600
    source.write_text(json.dumps(manifest))
    route.main()
    assert json.loads(output.read_text()) == manifest
