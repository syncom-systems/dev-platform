#!/bin/sh
# a project that resolves its Python tooling with a package manager: the platform refuses to call that fine
set -e
uv pip install --require-hashes -r requirements.txt
pip3 install --no-deps x
