# 0.25.0 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/52551679313) from tag `v0.25.0` on `3142306d9557fc915559771e53b36997d670fa3e`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show 3142306d9557fc915559771e53b36997d670fa3e:trust/policy.json > policy.json
git show 3142306d9557fc915559771e53b36997d670fa3e:tools/verify_release.py > verify_release.py
gh release download v0.25.0 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.25.0.tar.gz --version 0.25.0 \
  --source-revision 3142306d9557fc915559771e53b36997d670fa3e --archive-sha256 b8bbe244957c77ff33ee61a4a018f8c4bed2682aad593e611353e69e2219b6ae \
  --tree-digest dfb96c15d108e5d820cdecddb8a04372a66d6d8ed33bcac06ba3def4aa868db1 --environment d/dev-platform-0.25.0.build-environment.json \
  --continuity d/dev-platform-0.25.0.continuity.json --policy policy.json
```
