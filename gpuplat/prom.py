"""Read GPU utilisation series from Prometheus.

The metric is the NVIDIA DCGM exporter's DCGM_FI_DEV_GPU_UTIL, so the same query
works against a real GPU cluster.
"""
import json
import subprocess
import urllib.parse
import urllib.request

ALLOCATED_GPU_UTIL = 'DCGM_FI_DEV_GPU_UTIL{pod!=""}'


def http_fetcher(base_url):
    """Fetch from a Prometheus reachable over HTTP, e.g. http://localhost:9090."""
    def fetch(path, params):
        url = f"{base_url.rstrip('/')}{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=30) as response:
            return json.load(response)
    return fetch


def kubectl_fetcher(kubeconfig, namespace="monitoring", service="prometheus:9090"):
    """Fetch through the Kubernetes API proxy, so no port-forward is needed."""
    def fetch(path, params):
        raw = f"/api/v1/namespaces/{namespace}/services/{service}/proxy{path}?{urllib.parse.urlencode(params)}"
        out = subprocess.run(["kubectl", "--kubeconfig", str(kubeconfig), "get", "--raw", raw],
                             capture_output=True, text=True, check=True).stdout
        return json.loads(out)
    return fetch


def gpu_util_series(fetch, start, end, step):
    """Return [{namespace, pod, gpu, model, node, samples: [(t, util)]}] for allocated GPUs."""
    body = fetch("/api/v1/query_range", {"query": ALLOCATED_GPU_UTIL, "start": start, "end": end, "step": step})
    if body.get("status") != "success":
        raise RuntimeError(f"Prometheus query failed: {body}")
    series = []
    for item in body["data"]["result"]:
        labels = item["metric"]
        series.append({
            "namespace": labels.get("namespace", ""),
            "pod": labels.get("pod", ""),
            "gpu": labels.get("UUID") or labels.get("gpu", ""),
            "model": labels.get("modelName", "unknown"),
            "node": labels.get("node", ""),
            "samples": [(float(t), float(v)) for t, v in item["values"]],
        })
    return series
