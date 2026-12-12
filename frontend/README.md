# horae frontend

Vue 3 + Vuetify + TypeScript. Node is installed locally into `node_venv/` (version in `.node-version`).

```bash
scripts/setup-node.sh            # install Node into frontend/node_venv
scripts/npm.sh ci                # install dependencies
scripts/npm.sh run dev           # dev server, proxies the API to 127.0.0.1:8000
scripts/npm.sh run build         # type-check and build into dist/ (committed)
scripts/npm.sh run api:generate  # regenerate src/api/schema.d.ts from the backend
```
