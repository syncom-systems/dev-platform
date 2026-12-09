# 0.19.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/48285352374) from tag `v0.19.0` on `70f39c102f46c80e844ab43bd5d4d88464a20410`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 70f39c102f46c80e844ab43bd5d4d88464a20410:trust/policy.json > policy.json
git show 70f39c102f46c80e844ab43bd5d4d88464a20410:tools/verify_release.py > verify_release.py
gh release download v0.19.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.19.0.tar.gz --version 0.19.0 \
  --source-revision 70f39c102f46c80e844ab43bd5d4d88464a20410 --archive-sha256 f01e6153c9e89478696d794a9866f985a538e51f60f2121286ed2b9175eea120 \
  --tree-digest bb256d82abd31736d368951c5f3ebc4f3683fe6c856ed7d4efcd3195eb8b6945 --environment d/dev-platform-0.19.0.build-environment.json \
  --continuity d/dev-platform-0.19.0.continuity.json --policy policy.json
```
