"""Small real Kubernetes HTTPS client with rotating file-based credentials."""
from __future__ import annotations

from pathlib import Path
import ssl
from urllib.parse import quote

import httpx

from .configuration import _url
from .models import AttemptConflict, ClusterUnavailable, dns_label


class KubernetesTransportUnavailable(ClusterUnavailable):
    """No API response was available because of a network error or timeout."""


class KubernetesError(ClusterUnavailable):
    def __init__(self, method, resource, status):
        self.status_code = status
        # Response bodies can contain submitted credentials or private paths.
        # Keep transport diagnostics bounded and independent of response text.
        super().__init__(f"Kubernetes {method} {resource} failed (HTTP {status})")


class KubernetesClient:
    def __init__(self, api_url, namespace, *, token_path=None, ca_path=None,
                 client_certificate=None, client_key=None, client=None):
        self.api_url = _url(api_url)
        self.namespace = dns_label(namespace, "Kubernetes namespace")
        self.token_path = Path(token_path) if token_path else None
        self._owns_client = client is None
        if client is None:
            context = ssl.create_default_context(cafile=str(ca_path) if ca_path else None)
            if client_certificate:
                context.load_cert_chain(client_certificate, client_key)
            client = httpx.Client(base_url=self.api_url, verify=context,
                                  timeout=httpx.Timeout(30, connect=10), follow_redirects=False,
                                  trust_env=False)
        self.client = client

    @classmethod
    def from_configuration(cls, config):
        return cls(config.api_url, config.namespace, token_path=config.token_path,
                   ca_path=config.ca_path, client_certificate=config.client_certificate,
                   client_key=config.client_key)

    def close(self):
        if self._owns_client:
            self.client.close()

    def _request(self, method, path, *, body=None, params=None, missing=False):
        headers = {"Accept": "application/json"}
        if self.token_path is not None:
            try:
                token = self.token_path.read_text().strip()
            except OSError as exc:
                raise ClusterUnavailable("Kubernetes service-account token file is unavailable") from exc
            if not token or len(token) > 64 * 1024 or any(character.isspace() for character in token):
                raise ClusterUnavailable("Kubernetes service-account token file is invalid")
            headers["Authorization"] = "Bearer " + token
        if method == "PATCH":
            headers["Content-Type"] = "application/merge-patch+json"
        try:
            response = self.client.request(method, self.api_url + path, json=body, params=params, headers=headers)
        except (httpx.NetworkError, httpx.TimeoutException) as exc:
            raise KubernetesTransportUnavailable(f"Kubernetes {method} transport unavailable") from exc
        except httpx.HTTPError as exc:
            raise ClusterUnavailable(f"Kubernetes {method} transport unavailable") from exc
        if missing and response.status_code == 404:
            return None
        if response.status_code == 409:
            raise AttemptConflict(f"Kubernetes {method} resource version or name conflict")
        if not 200 <= response.status_code < 300:
            raise KubernetesError(method, path, response.status_code)
        try:
            value = response.json()
        except ValueError as exc:
            raise ClusterUnavailable("Kubernetes returned an invalid JSON response") from exc
        if not isinstance(value, dict):
            raise ClusterUnavailable("Kubernetes returned a non-object response")
        return value

    def _collection(self, kind):
        prefix = "/apis/batch/v1" if kind == "jobs" else "/api/v1"
        return f"{prefix}/namespaces/{self.namespace}/{kind}"

    def _object(self, kind, name):
        dns_label(name)
        return self._collection(kind) + "/" + quote(name, safe="")

    def create_job(self, manifest):
        return self._request("POST", self._collection("jobs"), body=manifest)

    def get_job(self, name):
        return self._request("GET", self._object("jobs", name), missing=True)

    def list_jobs(self, *, label_selector=None):
        return self._list(self._collection("jobs"), label_selector)

    def delete_job(self, name, *, uid, grace_seconds=30):
        return self._delete("jobs", name, uid, grace_seconds)

    def patch_job(self, name, *, uid, resource_version, changes):
        return self._patch("jobs", name, uid, resource_version, changes)

    def get_pod(self, name):
        return self._request("GET", self._object("pods", name), missing=True)

    def list_pods(self, *, label_selector=None):
        return self._list(self._collection("pods"), label_selector)

    def delete_pod(self, name, *, uid, grace_seconds=30):
        return self._delete("pods", name, uid, grace_seconds)

    def patch_pod(self, name, *, uid, resource_version, changes):
        return self._patch("pods", name, uid, resource_version, changes)

    def _delete(self, kind, name, uid, grace_seconds):
        if not isinstance(uid, str) or not uid or type(grace_seconds) is not int or grace_seconds < 1:
            raise ValueError("Deletion requires an exact UID and nonzero termination grace")
        return self._request("DELETE", self._object(kind, name), body={"apiVersion": "v1", "kind": "DeleteOptions",
            "preconditions": {"uid": uid}, "propagationPolicy": "Foreground",
            "gracePeriodSeconds": grace_seconds}, missing=True)

    def _patch(self, kind, name, uid, resource_version, changes):
        if not uid or not resource_version:
            raise ValueError("Kubernetes mutation requires observed UID and resourceVersion")
        body = {**changes, "metadata": {**changes.get("metadata", {}), "uid": uid,
                                        "resourceVersion": resource_version}}
        return self._request("PATCH", self._object(kind, name), body=body)

    def _list(self, path, label_selector):
        items, continuation = [], None
        while True:
            params = {"limit": "500"}
            if label_selector:
                params["labelSelector"] = label_selector
            if continuation:
                params["continue"] = continuation
            value = self._request("GET", path, params=params)
            if not isinstance(value.get("items"), list):
                raise ClusterUnavailable("Kubernetes list response has no item array")
            items.extend(value["items"])
            continuation = value.get("metadata", {}).get("continue")
            if not continuation:
                return items

    def list_nodes(self, *, label_selector=None):
        return self._list("/api/v1/nodes", label_selector)

    def create_secret(self, manifest):
        return self._request("POST", self._collection("secrets"), body=manifest)

    def get_secret(self, name):
        return self._request("GET", self._object("secrets", name), missing=True)

    def delete_secret(self, name, *, uid):
        return self._delete("secrets", name, uid, 1)

    def create_config_map(self, manifest):
        return self._request("POST", self._collection("configmaps"), body=manifest)

    def get_config_map(self, name):
        return self._request("GET", self._object("configmaps", name), missing=True)

    def delete_config_map(self, name, *, uid):
        return self._delete("configmaps", name, uid, 1)

    def version(self):
        return self._request("GET", "/version")
