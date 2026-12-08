# 0.18.1 (verified)

Published by release.yml (https://github.com/syncom-systems/dev-platform/actions/runs/48149313760) from tag `v0.18.1` on `e8dbf3e557e98307b7f9d7b96b045a35c50e062d`. Generated
by `tools/release.py records`. Identity and pins: `identity.json`. Records: `verification.ci.json` (the workflow's),
`verification.independent.json` (the tagged verifier and policy, re-run outside CI), `build-environment.json`,
`continuity.json`, `homebrew/dev-platform.rb` (the tap formula).

Reproduce (a release is verified with the verifier and policy of its own source revision):
```
git show e8dbf3e557e98307b7f9d7b96b045a35c50e062d:trust/policy.json > policy.json
git show e8dbf3e557e98307b7f9d7b96b045a35c50e062d:tools/verify_release.py > verify_release.py
gh release download v0.18.1 --repo syncom-systems/dev-platform --dir d
python3 -I verify_release.py d/dev-platform-0.18.1.tar.gz --version 0.18.1 \
  --source-revision e8dbf3e557e98307b7f9d7b96b045a35c50e062d --archive-sha256 b4eb9ed85893890ea47a196a11e831b97bb9db2b2aeca89c88188720bbc99f9a \
  --tree-digest 4120b16199b6f9966ebaabcbebbe17355b1247ac378173f337823bd4633fce68 --environment d/dev-platform-0.18.1.build-environment.json \
  --continuity d/dev-platform-0.18.1.continuity.json --policy policy.json
```
