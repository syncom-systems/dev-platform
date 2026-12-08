# 0.18.2 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/48182261349) from tag `v0.18.2` on `5c919f29a2e67c1c4bfa167c2580470c5c1d172c`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 5c919f29a2e67c1c4bfa167c2580470c5c1d172c:trust/policy.json > policy.json
git show 5c919f29a2e67c1c4bfa167c2580470c5c1d172c:tools/verify_release.py > verify_release.py
gh release download v0.18.2 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.18.2.tar.gz --version 0.18.2 \
  --source-revision 5c919f29a2e67c1c4bfa167c2580470c5c1d172c --archive-sha256 7fb2914467462b661f4add8c1613986b3ca9873bda01559e7e4cf8888c85ee49 \
  --tree-digest 700cc828ca51dbcbb293f47e75a665e3f9be235f007301aaf578726d7e3061d5 --environment d/dev-platform-0.18.2.build-environment.json \
  --continuity d/dev-platform-0.18.2.continuity.json --policy policy.json
```
