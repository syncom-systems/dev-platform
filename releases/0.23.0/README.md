# 0.23.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/52317494784) from tag `v0.23.0` on `98e13d859c920d1d2d4e5cae30d429870c305b32`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 98e13d859c920d1d2d4e5cae30d429870c305b32:trust/policy.json > policy.json
git show 98e13d859c920d1d2d4e5cae30d429870c305b32:tools/verify_release.py > verify_release.py
gh release download v0.23.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.23.0.tar.gz --version 0.23.0 \
  --source-revision 98e13d859c920d1d2d4e5cae30d429870c305b32 --archive-sha256 f8b38d266c7672e59a6104443d12259cd2c65f6ccbc0fce3429b6096cf6ade89 \
  --tree-digest e969cd783ceba59d3bdfe1a592db049f04ea532f76130de5cf2a8e65fceb090e --environment d/dev-platform-0.23.0.build-environment.json \
  --continuity d/dev-platform-0.23.0.continuity.json --policy policy.json
```
