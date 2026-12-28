# 0.24.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/52407576684) from tag `v0.24.0` on `fdc0bc3a7c43471d7bfce3758e0cbc4653a833cb`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show fdc0bc3a7c43471d7bfce3758e0cbc4653a833cb:trust/policy.json > policy.json
git show fdc0bc3a7c43471d7bfce3758e0cbc4653a833cb:tools/verify_release.py > verify_release.py
gh release download v0.24.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.24.0.tar.gz --version 0.24.0 \
  --source-revision fdc0bc3a7c43471d7bfce3758e0cbc4653a833cb --archive-sha256 5c3777837b68e7b7b81bbe96ece7391ad07a251a64c780107483a22199b4a3b7 \
  --tree-digest ebac51fb01a4259277764718952737db3688dc9415840a55b51801a91809f209 --environment d/dev-platform-0.24.0.build-environment.json \
  --continuity d/dev-platform-0.24.0.continuity.json --policy policy.json
```
