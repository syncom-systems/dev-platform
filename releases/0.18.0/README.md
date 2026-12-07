# 0.18.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/47912636028) from tag `v0.18.0` on `1490145aceb8dd079107c9ccbb7e03432a69548d`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 1490145aceb8dd079107c9ccbb7e03432a69548d:trust/policy.json > policy.json
git show 1490145aceb8dd079107c9ccbb7e03432a69548d:tools/verify_release.py > verify_release.py
gh release download v0.18.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.18.0.tar.gz --version 0.18.0 \
  --source-revision 1490145aceb8dd079107c9ccbb7e03432a69548d --archive-sha256 152f092e4fec81aedda1fabe5be2396ee8780e911e4a5815e6a98f7aa5f119f3 \
  --tree-digest f8827207df945aea03c7a166670f29334faf885b2a0c5aaa904189e84554fd62 --environment d/dev-platform-0.18.0.build-environment.json \
  --continuity d/dev-platform-0.18.0.continuity.json --policy policy.json
```
