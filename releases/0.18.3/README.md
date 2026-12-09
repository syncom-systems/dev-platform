# 0.18.3 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/48207387053) from tag `v0.18.3` on `7a43721ae10a5f0de1e42b4224b296b12b2d6b7e`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 7a43721ae10a5f0de1e42b4224b296b12b2d6b7e:trust/policy.json > policy.json
git show 7a43721ae10a5f0de1e42b4224b296b12b2d6b7e:tools/verify_release.py > verify_release.py
gh release download v0.18.3 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.18.3.tar.gz --version 0.18.3 \
  --source-revision 7a43721ae10a5f0de1e42b4224b296b12b2d6b7e --archive-sha256 cb3c13e1d250d1f89267c3df3edbdb289a550fd750270ef68876b987cf3ac530 \
  --tree-digest 9d85706d3a6e492d46084a06dc5fd93d298c97ecbde9b12a10a5082e127772f8 --environment d/dev-platform-0.18.3.build-environment.json \
  --continuity d/dev-platform-0.18.3.continuity.json --policy policy.json
```
