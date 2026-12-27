# 0.22.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/52186875000) from tag `v0.22.0` on `d8318fa5407ee68ab5e07e8266b82a0f1bd15ec9`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show d8318fa5407ee68ab5e07e8266b82a0f1bd15ec9:trust/policy.json > policy.json
git show d8318fa5407ee68ab5e07e8266b82a0f1bd15ec9:tools/verify_release.py > verify_release.py
gh release download v0.22.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.22.0.tar.gz --version 0.22.0 \
  --source-revision d8318fa5407ee68ab5e07e8266b82a0f1bd15ec9 --archive-sha256 9770276a829aa4f55b3921ea2f8807609736bf9ab07f9ebe661c91267fc6c711 \
  --tree-digest 3d6830aa2beadc88c01799e225e7d2ea8f1e3f7f29bf54cedd7111106fb66ce1 --environment d/dev-platform-0.22.0.build-environment.json \
  --continuity d/dev-platform-0.22.0.continuity.json --policy policy.json
```
