# 0.20.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/48437530035) from tag `v0.20.0` on `00985a9b10f07744f8dae55d6196782937e34095`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 00985a9b10f07744f8dae55d6196782937e34095:trust/policy.json > policy.json
git show 00985a9b10f07744f8dae55d6196782937e34095:tools/verify_release.py > verify_release.py
gh release download v0.20.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.20.0.tar.gz --version 0.20.0 \
  --source-revision 00985a9b10f07744f8dae55d6196782937e34095 --archive-sha256 286aef401527aedb9b9905d8efa1623b12cc11ff82b39276478186704b29dad8 \
  --tree-digest f3552825f6c2b48ac4630529c718e37c9afe1ea77ebfb17b450b0aa333aa95ab --environment d/dev-platform-0.20.0.build-environment.json \
  --continuity d/dev-platform-0.20.0.continuity.json --policy policy.json
```
