# 0.26.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/53275442944) from tag `v0.26.0` on `ceedc62baf3cde1316d81c27f38b22f36959a3ff`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show ceedc62baf3cde1316d81c27f38b22f36959a3ff:trust/policy.json > policy.json
git show ceedc62baf3cde1316d81c27f38b22f36959a3ff:tools/verify_release.py > verify_release.py
gh release download v0.26.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.26.0.tar.gz --version 0.26.0 \
  --source-revision ceedc62baf3cde1316d81c27f38b22f36959a3ff --archive-sha256 d2c6e8e3be2782caabcdab5beffad9b832c1be219363d858b40838be97b50f0d \
  --tree-digest 48d8be460e57c72eaac68237c7fd472c486bdbd7ef7b3fdb1f60bfc99670ec99 --environment d/dev-platform-0.26.0.build-environment.json \
  --continuity d/dev-platform-0.26.0.continuity.json --policy policy.json
```
