"""Render the recovery receiver's host alias and single-address policy for this site."""

import argparse
from hashlib import sha256
import http.client
from ipaddress import IPv4Address, IPv4Network
import json
from pathlib import Path
import socket
import ssl
import sys
from urllib.parse import urlsplit


def endpoint(issuer):
    url = urlsplit(issuer)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.password is not None or url.port not in (None, 443) or url.query
            or url.fragment or url.path.endswith("/") or not issuer.isascii()):
        raise ValueError("The enrolled issuer must be a canonical HTTPS URL")
    return url


def discovery(issuer, address):
    url = endpoint(issuer)
    path = url.path + "/.well-known/openid-configuration"
    context = ssl.create_default_context()
    with socket.create_connection((str(IPv4Address(address)), 443), timeout=6) as connection:
        with context.wrap_socket(connection, server_hostname=url.hostname) as peer:
            certificate = sha256(peer.getpeercert(binary_form=True)).hexdigest()
            peer.sendall(f"GET {path} HTTP/1.1\r\nHost: {url.netloc}\r\nConnection: close\r\n\r\n".encode("ascii"))
            with http.client.HTTPResponse(peer) as response:
                response.begin()
                if response.status != 200:
                    raise ValueError(f"Issuer discovery returned HTTP {response.status}")
                body = response.read(131073)
    if len(body) > 131072:
        raise ValueError("Issuer discovery document exceeded its size limit")
    document = json.loads(body)
    if (not isinstance(document, dict) or document.get("issuer") != issuer
            or document.get("authorization_endpoint") != issuer + "/authorization"):
        raise ValueError("Discovery did not match the enrolled issuer and authorization endpoint")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--address", help="Verify a site-local route to the same provider")
    args = parser.parse_args()
    document = json.loads(args.manifest.read_bytes())
    resolve(document, args.issuer, args.address)
    json.dump(document, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
