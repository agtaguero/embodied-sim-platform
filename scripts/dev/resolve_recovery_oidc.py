"""Render the recovery receiver's host alias and single-address policy for this site."""

import argparse
from hashlib import sha256
import http.client
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile
from urllib.parse import urlsplit


def endpoint(issuer):
    url = urlsplit(issuer)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.port not in (None, 443) or url.query
            or url.fragment or url.path.endswith("/") or not issuer.isascii()):
        raise ValueError("The enrolled issuer must be a canonical HTTPS URL")
    return url


def _public_json(url, path, address):
    context = ssl.create_default_context()
    with socket.create_connection((str(IPv4Address(address)), 443), timeout=6) as connection:
        with context.wrap_socket(connection, server_hostname=url.hostname) as peer:
            certificate = sha256(peer.getpeercert(binary_form=True)).hexdigest()
            peer.sendall(f"GET {path} HTTP/1.1\r\nHost: {url.netloc}\r\nConnection: close\r\n\r\n".encode("ascii"))
            with http.client.HTTPResponse(peer) as response:
                response.begin()
                if response.status != 200:
                    raise ValueError(f"Provider endpoint returned HTTP {response.status}")
                body = response.read(131073)
    if len(body) > 131072:
        raise ValueError("Provider document exceeded its size limit")
    return json.loads(body), certificate


def discovery(issuer, address):
    url = endpoint(issuer)
    document, certificate = _public_json(url, url.path + "/.well-known/openid-configuration", address)
    if (not isinstance(document, dict) or document.get("issuer") != issuer
            or document.get("authorization_endpoint") != issuer + "/authorization"):
        raise ValueError("Discovery did not match the enrolled issuer and authorization endpoint")
    for field in ("token_endpoint", "jwks_uri"):
        value = document.get(field)
        if not isinstance(value, str) or not value.isascii() or any(ch.isspace() for ch in value):
            raise ValueError(f"Invalid provider {field}")
        location = urlsplit(value)
        if (location.scheme != "https" or location.hostname != url.hostname or location.port not in (None, 443)
                or location.username is not None or location.password is not None or not location.path or location.fragment):
            raise ValueError(f"Provider {field} is outside the enrolled HTTPS route")
    keys_url = urlsplit(document["jwks_uri"])
    key_set, _ = _public_json(url, keys_url.path + ("?" + keys_url.query if keys_url.query else ""), address)
    if not isinstance(key_set, dict) or not isinstance(key_set.get("keys"), list) or not any(
        isinstance(key, dict) and key.get("kty") for key in key_set["keys"]
    ):
        raise ValueError("The provider has no usable public signing keys")
    return certificate


def route_fields(document, issuer):
    hostname = endpoint(issuer).hostname
    objects = document["items"]
    name = "launch-preview-oidc-standby"
    workload, = (o for o in objects if o["kind"] == "StatefulSet" and o["metadata"]["name"] == name)
    policy, = (o for o in objects if o["kind"] == "NetworkPolicy"
               and o["metadata"]["name"] == name and o["metadata"]["namespace"] == workload["metadata"]["namespace"])
    template = workload["spec"]["template"]
    pod = template["spec"]
    receiver, = (c for c in pod["initContainers"] if c["name"] == "receive")
    proxy, = (c for c in pod["containers"] if c["name"] == "oauth2-proxy")
    enrolled = [v.get("value") for v in receiver["env"] if v["name"] == "FORMAL_OIDC_ISSUER"]
    arguments = [a for a in proxy["args"] if a.startswith("--oidc-issuer-url=")]
    alias, = pod["hostAliases"]
    network = policy["spec"]
    rule, = network["egress"]
    destination, = rule["to"]
    block = destination["ipBlock"]
    selector = network["podSelector"]
    if (enrolled != [issuer] or arguments != ["--oidc-issuer-url=" + issuer]
            or alias["hostnames"] != [hostname] or network.get("ingress")
            or set(network["policyTypes"]) != {"Ingress", "Egress"}
            or selector != {"matchLabels": {"simlab.formal/component": "oauth2-proxy"}}
            or not selector["matchLabels"].items() <= template["metadata"]["labels"].items()
            or rule["ports"] != [{"protocol": "TCP", "port": 443}]
            or set(destination) != {"ipBlock"} or set(block) != {"cidr"}
            or IPv4Network(block["cidr"]) != IPv4Network(str(IPv4Address(alias["ip"])) + "/32")):
        raise ValueError("The receiver and its isolated egress policy do not match the enrolled route")
    return alias, block


def resolve(document, issuer, address=None):
    alias, block = route_fields(document, issuer)
    if address is None:
        rows = socket.getaddrinfo(endpoint(issuer).hostname, 443, socket.AF_INET, socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(row[4][0] for row in rows))
        addresses.sort(key=lambda ip: ip != alias["ip"])
    else:
        addresses = [str(IPv4Address(address))]
    last = None
    for ip in addresses:
        try:
            certificate = discovery(issuer, ip)
        except (ValueError, OSError, http.client.HTTPException) as error:
            last = error
            continue
        alias["ip"] = ip
        block["cidr"] = ip + "/32"
        return {"address": ip, "certificateSha256": certificate, "issuer": issuer}
    raise ValueError("No address passed TLS and the enrolled provider's discovery checks") from last


def load_manifest(path):
    objects = []
    raw = path.read_text()
    try:
        resources = [json.loads(raw)]
    except json.JSONDecodeError:
        if path.suffix.lower() == ".json" or raw.lstrip().startswith(("{", "[")):
            raise
        import yaml
        # Kubernetes decodes unquoted date/timestamp scalars as JSON strings.
        class ManifestLoader(yaml.SafeLoader):
            pass
        def number(loader, node):
            if ":" in node.value:
                return node.value
            return (loader.construct_yaml_int(node) if node.tag.endswith(":int") else loader.construct_yaml_float(node))
        ManifestLoader.add_constructor("tag:yaml.org,2002:timestamp", ManifestLoader.construct_scalar)
        for tag in ("int", "float"):
            ManifestLoader.add_constructor("tag:yaml.org,2002:" + tag, number)
        resources = [doc for doc in yaml.load_all(raw, Loader=ManifestLoader) if doc is not None]
    metadata = {"apiVersion": "v1", "kind": "List"}
    for resource in resources:
        if resource is None:
            continue
        if not isinstance(resource, dict):
            raise ValueError("Expected a Kubernetes object or List")
        if resource.get("kind") == "List" or "kind" not in resource and "items" in resource:
            if not isinstance(resource["items"], list):
                raise ValueError("Expected Kubernetes List items")
            objects.extend(resource["items"])
            if len(resources) == 1:
                metadata.update(resource)
        else:
            objects.append(resource)
    if not all(isinstance(obj, dict) and isinstance(obj.get("kind"), str) and isinstance(obj.get("metadata"), dict)
               for obj in objects):
        raise ValueError("Expected Kubernetes objects with kind and metadata")
    document = {**metadata, "items": objects}
    json.dumps(document, allow_nan=False)
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--address", help="Verify a site-local route to the same provider")
    parser.add_argument("--output", type=Path, help="Atomically write the verified Kubernetes List")
    args = parser.parse_args()
    if args.output and args.output.resolve() == args.manifest.resolve():
        parser.error("Choose a separate output file for the restored route")
    document = load_manifest(args.manifest)
    resolve(document, args.issuer, args.address)
    if args.output is None:
        json.dump(document, sys.stdout, indent=2)
        print()
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=args.output.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(document, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, args.output)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
