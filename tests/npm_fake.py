"""A registry of invented npm packages, for the resolver's tests."""

import base64
import hashlib
import json

from dev_platform import npmdeps


def integrity(name, version):
    return "sha512-" + base64.b64encode(hashlib.sha512(f"{name}@{version}".encode()).digest()).decode()


def manifest(name, version, **fields):
    return {
        "name": name,
        "version": version,
        "dist": {
            "tarball": f"{npmdeps.REGISTRY}{name}/-/{name.rsplit('/', 1)[-1]}-{version}.tgz",
            "integrity": integrity(name, version),
        },
        **fields,
    }


class FakeNpm:
    """`add(name, version, dependencies={...}, ...)`; `get` is what `npmdeps.lock(get=)` takes."""

    def __init__(self):
        self.docs = {}
        self.asked = []

    def add(self, name, version, latest=True, **fields):
        doc = self.docs.setdefault(name, {"name": name, "dist-tags": {}, "versions": {}})
        doc["versions"][version] = manifest(name, version, **fields)
        if latest:
            doc["dist-tags"]["latest"] = version
        return self

    def get(self, url, accept=None):
        self.asked.append(url)
        for name, doc in self.docs.items():
            if url == npmdeps.package_url(name):
                return json.dumps(doc).encode()
        raise OSError(f"404 {url}")
