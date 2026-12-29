// Run with node tests/review_sprint18_5_workspace.mjs. Real Pinia, simulated responses.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';

const webRequire = createRequire(new URL('../web/package.json', import.meta.url));
const { createPinia, defineStore } = webRequire('pinia');
const ts = webRequire('typescript');
const source = readFileSync(new URL('../web/src/stores/workspace.ts', import.meta.url), 'utf8')
  .replace(/^import[\s\S]*?;\s*$/gm, '')
  .replace(/\bexport\s+/g, '');
const cache = new Map();
const local = {
  get: k => cache.get(k),
  set: (k, v) => cache.set(k, v),
  remove: k => cache.delete(k),
};
const first = { workspace_id: 1, capabilities: { can_configure: true } };
const second = { workspace_id: 2, capabilities: { can_configure: false } };
let rows = [first, second];
const api = { myPermissions: async () => ({ user: { id: 4, is_superuser: false }, workspaces: rows }) };
const useStore = new Function('defineStore', 'Local', 'WORKSPACE_STORAGE_KEY', 'workspaceApi',
  ts.transpile(source, { target: ts.ScriptTarget.ES2020 }) + '\nreturn useWorkspaceStore;'
)(defineStore, local, 'active', api);
const store = useStore(createPinia());
await store.fetchPermissions();
store.setActiveWorkspace(2);
const state = () => [store.activeWorkspaceId, store.activeCapabilities.can_configure, cache.get('active')];
assert.deepEqual(state(), [2, false, 2]);
rows = [first];
await store.fetchPermissions();
assert.deepEqual(state(), [null, false, undefined], 'Revocation must not silently activate another workspace');
