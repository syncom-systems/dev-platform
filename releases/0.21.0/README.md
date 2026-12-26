# 0.21.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/52012741915) from tag `v0.21.0` on `a502928cb8dfc8a5d36670616ca97a4c737648e7`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show a502928cb8dfc8a5d36670616ca97a4c737648e7:trust/policy.json > policy.json
git show a502928cb8dfc8a5d36670616ca97a4c737648e7:tools/verify_release.py > verify_release.py
gh release download v0.21.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.21.0.tar.gz --version 0.21.0 \
  --source-revision a502928cb8dfc8a5d36670616ca97a4c737648e7 --archive-sha256 05f17ffc718b56d674c856deca55c9a2091b24c91f91da78430350564d682088 \
  --tree-digest c3d9fdf9b162994ea0d8ddb75f91ba9fddbd04ebb0fd6557ba99fc7b42c147d5 --environment d/dev-platform-0.21.0.build-environment.json \
  --continuity d/dev-platform-0.21.0.continuity.json --policy policy.json
```
