/**
 * Controlled-Promise Behavioral Regression Tests for Round 4 Frontend Fixes (#01, #11).
 * Transpiles and executes the ACTUAL script logic from:
 *   - web/src/views/bubusentry/alerts/index.vue
 *   - web/src/views/bubusentry/statuspage/index.vue
 * using esbuild from web/node_modules so race conditions and failure paths are verified behaviorally.
 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(__dirname, '..');
const require = createRequire(path.join(repoRoot, 'web', 'package.json'));
const esbuild = require('esbuild');

function extractScriptSetup(vueRelPath) {
	const raw = fs.readFileSync(path.join(repoRoot, vueRelPath), 'utf8');
	const match = raw.match(/<script\b[^>]*\bsetup\b[^>]*>([\s\S]*?)<\/script>/);
	assert.ok(match, `Could not find <script setup> in ${vueRelPath}`);
	return match[1];
}

function extractFunctionSource(script, fnName) {
	const re = new RegExp(`(?:async\\s+)?function\\s+${fnName}\\s*\\(`);
	const m = re.exec(script);
	assert.ok(m, `Could not locate function ${fnName}`);
	const idx = m.index;
	const parenStart = script.indexOf('(', idx);
	let pDepth = 0;
	let parenEnd = -1;
	for (let i = parenStart; i < script.length; i++) {
		if (script[i] === '(') pDepth++;
		else if (script[i] === ')') {
			pDepth--;
			if (pDepth === 0) {
				parenEnd = i;
				break;
			}
		}
	}
	assert.ok(parenEnd > parenStart, `Unbalanced parens for ${fnName}`);
	const braceStart = script.indexOf('{', parenEnd);
	let depth = 0;
	for (let i = braceStart; i < script.length; i++) {
		if (script[i] === '{') depth++;
		else if (script[i] === '}') {
			depth--;
			if (depth === 0) {
				return script.slice(idx, i + 1);
			}
		}
	}
	throw new Error(`Unbalanced braces for ${fnName}`);
}

function transpileTs(tsCode) {
	return esbuild.transformSync(tsCode, { loader: 'ts', target: 'es2022' }).code;
}

function deferred() {
	let resolve, reject;
	const promise = new Promise((res, rej) => {
		resolve = res;
		reject = rej;
	});
	return { promise, resolve, reject };
}

function ref(v) {
	return { value: v };
}

function findModularDictPairs(dir, pairs = []) {
	const entries = fs.readdirSync(dir, { withFileTypes: true });
	const hasZh = entries.some((e) => e.isFile() && e.name === 'zh-cn.ts');
	const hasEn = entries.some((e) => e.isFile() && e.name === 'en.ts');
	if (hasZh || hasEn) {
		pairs.push({ dir, zh: path.join(dir, 'zh-cn.ts'), en: path.join(dir, 'en.ts') });
	}
	for (const e of entries) {
		if (e.isDirectory()) findModularDictPairs(path.join(dir, e.name), pairs);
	}
	return pairs;
}

function loadTsDict(filePath) {
	const raw = fs.readFileSync(filePath, 'utf8').replace(/export\s+default/, 'return');
	return new Function(transpileTs(raw))();
}

function deepMergeTestObjects(target, source) {
	for (const [k, v] of Object.entries(source)) {
		if (
			v &&
			typeof v === 'object' &&
			!Array.isArray(v) &&
			target[k] &&
			typeof target[k] === 'object' &&
			!Array.isArray(target[k])
		) {
			deepMergeTestObjects(target[k], v);
		} else {
			target[k] = v;
		}
	}
	return target;
}

function loadMergedBubuDicts() {
	const pairs = findModularDictPairs(path.join(repoRoot, 'web/src/i18n/pages/bubusentry'));
	const zh = {};
	const en = {};
	for (const p of pairs) {
		deepMergeTestObjects(zh, loadTsDict(p.zh));
		deepMergeTestObjects(en, loadTsDict(p.en));
	}
	return { pairs, zh, en };
}

function createLookupT(dictObj) {
	return (key, params) => {
		const parts = String(key).replace(/^message\./, '').split('.');
		let cur = dictObj;
		for (const p of parts) cur = cur?.[p];
		if (typeof cur !== 'string') return String(key);
		if (!params) return cur;
		return cur.replace(/\{([a-zA-Z0-9_]+)\}/g, (_, k) => (k in params ? String(params[k]) : `{${k}}`));
	};
}

// =========================================================================
// Test 1 (#11): alerts/index.vue loadAlertDetailTabs clears old alert #1 data
// immediately on switch and never leaves stale payload when alert #2 fails,
// and discards late responses from alert #1.
// =========================================================================
async function testAlertsDetailFailureAndRace() {
	const script = extractScriptSetup('web/src/views/bubusentry/alerts/index.vue');
	const fnLoad = extractFunctionSource(script, 'loadAlertDetailTabs');
	const fnSelect = extractFunctionSource(script, 'selectAlert');
	const jsCode = transpileTs(`
		let detailFetchGen = 0;
		${fnLoad}
		${fnSelect}
		return { loadAlertDetailTabs, selectAlert };
	`);

	const workspaceStore = { activeWorkspaceId: 10 };
	const selectedAlert = ref(null);
	const detailDrawerVisible = ref(false);
	const actionLogs = ref([]);
	const rawEvents = ref([]);
	const detailLoading = ref(false);
	const detailError = ref('');

	const calls = { logs: {}, raw: {} };
	const alertApi = {
		actionLogs: (id) => calls.logs[id].promise,
		rawEvents: (id) => calls.raw[id].promise,
	};

	const { zh: mergedZhDict } = loadMergedBubuDicts();
	const mockT = createLookupT(mergedZhDict);

	const factory = new Function(
		'workspaceStore',
		'selectedAlert',
		'detailDrawerVisible',
		'actionLogs',
		'rawEvents',
		'detailLoading',
		'detailError',
		'alertApi',
		't',
		jsCode
	);
	const { loadAlertDetailTabs, selectAlert } = factory(
		workspaceStore,
		selectedAlert,
		detailDrawerVisible,
		actionLogs,
		rawEvents,
		detailLoading,
		detailError,
		alertApi,
		mockT
	);

	// 1) Select Alert #1 and resolve both tabs cleanly
	calls.logs[1] = deferred();
	calls.raw[1] = deferred();
	selectAlert({ id: 1 });
	assert.equal(detailDrawerVisible.value, true, 'selectAlert must open FocusDetailDrawer');
	calls.logs[1].resolve({ results: [{ id: 101, comment: 'alert-1-log' }] });
	calls.raw[1].resolve({ results: [{ id: 201, payload: { from: 'alert-1' } }] });
	await new Promise((r) => setTimeout(r, 10));
	assert.equal(actionLogs.value.length, 1);
	assert.equal(rawEvents.value[0].id, 201);
	assert.equal(detailError.value, '');

	// 2) Switch to Alert #2 where rawEvents fails -> Alert #1's data MUST NOT remain!
	calls.logs[2] = deferred();
	calls.raw[2] = deferred();
	selectAlert({ id: 2 });
	// Immediately cleared upon switching before promises settle
	assert.deepEqual(actionLogs.value, []);
	assert.deepEqual(rawEvents.value, []);
	calls.logs[2].resolve({ results: [{ id: 102, comment: 'alert-2-log' }] });
	calls.raw[2].reject(new Error('502 Bad Gateway'));
	await new Promise((r) => setTimeout(r, 10));
	assert.equal(actionLogs.value.length, 1);
	assert.equal(actionLogs.value[0].id, 102);
	assert.deepEqual(rawEvents.value, []); // NEVER stale Alert #1 raw event!
	assert.ok(detailError.value.includes('原始报文加载失败'));
	assert.equal(detailLoading.value, false);

	// 3) Race: select Alert #3 (slow), then immediately select Alert #4 (fast), then Alert #3 resolves late
	calls.logs[3] = deferred();
	calls.raw[3] = deferred();
	calls.logs[4] = deferred();
	calls.raw[4] = deferred();
	selectAlert({ id: 3 });
	selectAlert({ id: 4 });
	calls.logs[4].resolve({ results: [{ id: 104 }] });
	calls.raw[4].resolve({ results: [{ id: 204 }] });
	await new Promise((r) => setTimeout(r, 10));
	assert.equal(rawEvents.value[0].id, 204);

	// Alert #3 resolves late -> MUST be discarded!
	calls.logs[3].resolve({ results: [{ id: 103 }] });
	calls.raw[3].resolve({ results: [{ id: 203 }] });
	await new Promise((r) => setTimeout(r, 10));
	assert.equal(actionLogs.value[0].id, 104);
	assert.equal(rawEvents.value[0].id, 204);
}

// =========================================================================
// Test 2 (#01 + #11): statuspage/index.vue openEditNotice blocks publish on
// detail failure, discards late detail after page switch, and mergeComponentOptions
// never mis-assigns components with missing status_page.
// =========================================================================
async function testStatusPageDetailFailureAndStaleGuard() {
	const pageScript = extractScriptSetup('web/src/views/bubusentry/statuspage/index.vue');
	const noticesScript = extractScriptSetup('web/src/views/bubusentry/statuspage/StatusPageNoticesTab.vue');
	const drawerScript = extractScriptSetup('web/src/views/bubusentry/statuspage/StatusPageDeliveryDrawer.vue');
	const fnReset = extractFunctionSource(pageScript, 'resetSelectedPageCaches');
	const fnResetEditor = extractFunctionSource(noticesScript, 'resetEditorState');
	const fnResetDrawer = extractFunctionSource(drawerScript, 'reset');
	const fnMerge = extractFunctionSource(pageScript, 'mergeComponentOptions');
	const fnHydrate = extractFunctionSource(noticesScript, 'hydrateNoticeEditor');
	const fnOpenEdit = extractFunctionSource(noticesScript, 'openEditNotice');
	const fnSubmit = extractFunctionSource(noticesScript, 'submitNotice');

	const jsCode = transpileTs(`
		let pageScopeGen = 0;
		let compSearchGen = 0;
		let editNoticeGen = 0;
		let deliveryReqGen = 0;
		const deliveryPagination = { total: 0 };
		const updateDialogVisible = { value: false };
		${fnResetEditor}
		${fnResetDrawer}
		const noticesTabRef = { value: { resetEditorState } };
		const deliveryDrawerRef = { value: { reset } };
		${fnReset}
		${fnMerge}
		${fnHydrate}
		${fnOpenEdit}
		${fnSubmit}
		return { resetSelectedPageCaches, mergeComponentOptions, openEditNotice, submitNotice };
	`);

	const workspaceStore = { activeWorkspaceId: 1 };
	const selectedPageId = ref(10);
	const canHandle = ref(true);
	const components = ref([]);
	const allPageComponents = ref([]);
	const notices = ref([]);
	const subscribers = ref([]);
	const compSelectorLoading = ref(false);
	const compSelectorError = ref('');
	const compPagination = { total: 0 };
	const noticePagination = { total: 0 };
	const subPagination = { total: 0 };
	const noticeDialogVisible = ref(false);
	const deliveryDrawerVisible = ref(false);
	const activeDeliveryNotice = ref(null);
	const deliveries = ref([]);
	const noticeDetailLoading = ref(false);
	const noticeDetailError = ref('');
	const noticeRepublishExisting = ref(false);
	const editingNoticeId = ref(null);
	const editingNoticeObj = ref(null);
	const noticeForm = {
		title: '',
		status: 'investigating',
		impact: 'minor',
		affected_component_ids: [],
		initial_message: '',
		publish_update_id: null,
		sync_component_status: true,
		notify_subscribers: true,
		is_published: false,
	};
	const editingNoticeDraftRevisions = {
		get value() {
			return (editingNoticeObj.value?.updates || []).filter((u) => u.is_public === false);
		},
	};
	const warnings = [];
	const ElMessage = {
		warning: (m) => warnings.push(m),
		success: () => {},
	};

	const apiCalls = { updateNotice: [], createNotice: [] };
	let getNoticeImpl = async () => {
		throw new Error('network error');
	};
	const statusPageApi = {
		getNotice: (id) => getNoticeImpl(id),
		updateNotice: async (id, payload) => {
			apiCalls.updateNotice.push({ id, payload });
		},
		createNotice: async (payload) => {
			apiCalls.createNotice.push(payload);
		},
	};
	const fetchDetails = async () => {};

	const { zh: mergedZhDict } = loadMergedBubuDicts();
	const mockT = createLookupT(mergedZhDict);

	const factory = new Function(
		'workspaceStore',
		'selectedPageId',
		'canHandle',
		'components',
		'allPageComponents',
		'notices',
		'subscribers',
		'compSelectorLoading',
		'compSelectorError',
		'compPagination',
		'noticePagination',
		'subPagination',
		'noticeDialogVisible',
		'deliveryDrawerVisible',
		'activeDeliveryNotice',
		'deliveries',
		'noticeDetailLoading',
		'noticeDetailError',
		'noticeRepublishExisting',
		'editingNoticeId',
		'editingNoticeObj',
		'noticeForm',
		'editingNoticeDraftRevisions',
		'ElMessage',
		'statusPageApi',
		'fetchDetails',
		't',
		jsCode
	);
	const { resetSelectedPageCaches, mergeComponentOptions, openEditNotice, submitNotice } = factory(
		workspaceStore,
		selectedPageId,
		canHandle,
		components,
		allPageComponents,
		notices,
		subscribers,
		compSelectorLoading,
		compSelectorError,
		compPagination,
		noticePagination,
		subPagination,
		noticeDialogVisible,
		deliveryDrawerVisible,
		activeDeliveryNotice,
		deliveries,
		noticeDetailLoading,
		noticeDetailError,
		noticeRepublishExisting,
		editingNoticeId,
		editingNoticeObj,
		noticeForm,
		editingNoticeDraftRevisions,
		ElMessage,
		statusPageApi,
		fetchDetails,
		mockT
	);

	// 1) #01: Detail load fails -> noticeDetailError set, submitNotice MUST block updateNotice!
	const listRow = {
		id: 55,
		status_page: 10,
		title: 'Draft Notice',
		status: 'investigating',
		impact: 'major',
		affected_components_info: [{ id: 701, name: 'Gateway' }],
		is_published: false,
	};
	await openEditNotice(listRow, true);
	assert.ok(noticeDetailError.value.includes('network error'));
	assert.equal(noticeDetailLoading.value, false);
	await submitNotice();
	assert.equal(apiCalls.updateNotice.length, 0, 'Must NOT submit when detail failed!');

	// 2) #11: mergeComponentOptions ignores items missing status_page without explicit scope
	allPageComponents.value = [];
	mergeComponentOptions([{ id: 999, name: 'UnknownPageComp' }]);
	assert.equal(allPageComponents.value.length, 0, 'Component without status_page must NOT be assigned to active page');
	mergeComponentOptions([{ id: 701, name: 'Gateway' }], 10);
	assert.equal(allPageComponents.value.length, 1);
	assert.equal(allPageComponents.value[0].status_page, 10);

	// 3) #11: Late getNotice response after switching pages MUST be discarded!
	const slowDetail = deferred();
	getNoticeImpl = () => slowDetail.promise;
	const pOpen = openEditNotice(listRow, false);
	// User switches from page 10 to page 20 before getNotice resolves
	selectedPageId.value = 20;
	resetSelectedPageCaches();
	slowDetail.resolve({
		...listRow,
		status_page: 10,
		updates: [{ id: 88, is_public: false, message: 'internal draft' }],
	});
	await pOpen;
	assert.equal(noticeDialogVisible.value, false, 'Dialog must stay closed after page switch');
	assert.equal(allPageComponents.value.length, 0, 'Page 10 components must NOT leak into Page 20');

	// 4) Round 5 #01: submitNotice sends expected_revision from editingNoticeObj
	selectedPageId.value = 10;
	resetSelectedPageCaches();
	getNoticeImpl = async () => ({
		...listRow,
		status_page: 10,
		revision: 4,
		is_published: true,
		updates: [{ id: 91, is_public: true, message: 'public v1' }],
	});
	await openEditNotice(listRow, false);
	noticeForm.title = 'Updated Title';
	await submitNotice();
	assert.equal(apiCalls.updateNotice.length, 1);
	assert.equal(apiCalls.updateNotice[0].payload.expected_revision, 4, 'Must send expected_revision on notice update');
}

// =========================================================================
// Test 3: Round 5 #10 — SlaGovernancePanel preserves retry_grace_hours = 0
// =========================================================================
async function testSlaGovernanceGraceZeroPreserved() {
	const script = extractScriptSetup('web/src/views/bubusentry/analytics/SlaGovernancePanel.vue');
	const fnOpenEdit = extractFunctionSource(script, 'openEditSub');
	const fnSaveSub = extractFunctionSource(script, 'saveSub');
	const jsCode = transpileTs(`
		${fnOpenEdit}
		${fnSaveSub}
		return { openEditSub, saveSub };
	`);

	const canConfigure = ref(true);
	const editingSubId = ref(null);
	const subDialogVisible = ref(false);
	const subSaving = ref(false);
	const subForm = {
		name: '',
		description: '',
		period: 'weekly',
		schedule_day: 1,
		schedule_hour: 9,
		retry_grace_hours: 24,
		timezone_name: 'Asia/Shanghai',
		channel: 1,
		include_sla: true,
		include_noise_top: true,
		include_open_postmortem_actions: true,
		is_active: true,
	};
	const savedPayloads = [];
	const analyticsApi = {
		updateReportSubscription: async (id, payload) => {
			savedPayloads.push({ id, payload });
		},
		createReportSubscription: async (payload) => {
			savedPayloads.push({ id: null, payload });
		},
	};
	const ElMessage = { warning: () => {}, success: () => {} };
	const fetchSubscriptions = async () => {};

	const { zh: mergedZhDict } = loadMergedBubuDicts();
	const factory = new Function(
		'canConfigure',
		'editingSubId',
		'subDialogVisible',
		'subSaving',
		'subForm',
		'analyticsApi',
		'ElMessage',
		'fetchSubscriptions',
		't',
		jsCode
	);
	const { openEditSub, saveSub } = factory(
		canConfigure,
		editingSubId,
		subDialogVisible,
		subSaving,
		subForm,
		analyticsApi,
		ElMessage,
		fetchSubscriptions,
		createLookupT(mergedZhDict)
	);

	openEditSub({
		id: 7,
		name: 'Zero Grace Report',
		description: '',
		period: 'weekly',
		schedule_day: 1,
		schedule_hour: 9,
		retry_grace_hours: 0,
		timezone_name: 'UTC',
		channel: 2,
		include_sla: true,
		include_noise_top: true,
		include_open_postmortem_actions: true,
		is_active: true,
	});
	assert.equal(subForm.retry_grace_hours, 0, 'openEditSub must preserve retry_grace_hours === 0');
	await saveSub();
	assert.equal(savedPayloads.length, 1);
	assert.equal(savedPayloads[0].payload.retry_grace_hours, 0, 'saveSub must persist retry_grace_hours === 0');
}

// =========================================================================
// Test 4: Round 5 #09 — useAlertStream seq=0 -> 2 gap & out-of-order resync
// =========================================================================
async function testUseAlertStreamSeqZeroAndOutOfOrder() {
	const src = fs.readFileSync(path.join(repoRoot, 'web/src/composables/useAlertStream.ts'), 'utf8');
	const loopStart = src.indexOf('for (const frame of frames)');
	assert.ok(loopStart !== -1, 'frame loop must exist in useAlertStream.ts');
	let depth = 0;
	let startBrace = src.indexOf('{', loopStart);
	let endBrace = -1;
	for (let i = startBrace; i < src.length; i++) {
		if (src[i] === '{') depth += 1;
		else if (src[i] === '}') {
			depth -= 1;
			if (depth === 0) {
				endBrace = i;
				break;
			}
		}
	}
	assert.ok(endBrace > startBrace, 'Could not find matching end brace of frame loop');
	const loopBody = src.slice(loopStart, endBrace + 1);
	const jsCode = transpileTs(`
		type StreamTransport = string;
		let lastSeenSeq: number | null = null;
		const transport = { value: 'unknown' };
		const status = { value: 'idle' };
		const lastSyncedAt = { value: 0 };
		const startDegradedPolling = (_wsId: number) => {};
		const stopDegradedPolling = () => {};
		function processFrames(frames: string[], workspaceId: number) {
			${loopBody}
		}
		return { processFrames, getLastSeenSeq: () => lastSeenSeq };
	`);

	const events = [];
	let reconnectCount = 0;
	const options = {
		onEvent: (ev, payload) => events.push({ ev, payload }),
		onReconnect: () => {
			reconnectCount += 1;
		},
	};
	const factory = new Function('options', jsCode);
	const { processFrames, getLastSeenSeq } = factory(options);

	// 1) Connect at seq=0 (empty workspace)
	processFrames(['event: connected\ndata: {"latest_seq": 0, "transport": "redis"}'], 1);
	assert.equal(getLastSeenSeq(), 0);
	assert.equal(reconnectCount, 0);

	// 2) First event seq=1 lost, receive seq=2 -> MUST trigger onReconnect (resync)
	processFrames(['event: alert.created\ndata: {"workspace_id": 1, "seq": 2, "data": {"id": 2}}'], 1);
	assert.equal(reconnectCount, 1, 'Gap 0 -> 2 must trigger snapshot resync');
	assert.equal(getLastSeenSeq(), 2);

	// 3) Stale/out-of-order seq=1 arrives -> MUST trigger resync and MUST NOT dispatch onEvent!
	processFrames(['event: alert.created\ndata: {"workspace_id": 1, "seq": 1, "data": {"id": 1}}'], 1);
	assert.equal(reconnectCount, 2, 'Out-of-order seq=1 after seq=2 must trigger resync');
	assert.equal(getLastSeenSeq(), 2, 'Out-of-order seq must NOT regress lastSeenSeq');
	assert.equal(events.length, 0, 'Gap/stale frames must NOT overwrite UI via onEvent');

	// 4) Next sequential event seq=3 arrives cleanly -> dispatches onEvent without resync
	processFrames(['event: alert.created\ndata: {"workspace_id": 1, "seq": 3, "data": {"id": 3}}'], 1);
	assert.equal(reconnectCount, 2);
	assert.equal(getLastSeenSeq(), 3);
	assert.equal(events.length, 1);
}

// =========================================================================
// Test 5: Round 6 #01 — Workflow execution detail race & confirm target lock
// =========================================================================
async function testWorkflowReviewDetailRaceAndWorkspaceSwitch() {
	const script = extractScriptSetup('web/src/views/bubusentry/workflows/index.vue');
	const fnMeta = extractFunctionSource(script, 'getInFlightStepMeta');
	const fnOpen = extractFunctionSource(script, 'openExecutionDetail');
	const fnSubmit = extractFunctionSource(script, 'submitWorkflowReview');
	const fnReset = extractFunctionSource(script, 'resetWorkspacePools');

	const jsCode = transpileTs(`
		let workspacePoolGen = 0;
		let execDetailGen = 0;
		let chanSearchGen = 0;
		let aiSearchGen = 0;
		let connSearchGen = 0;
		let spSearchGen = 0;
		${fnMeta}
		${fnOpen}
		${fnSubmit}
		${fnReset}
		return { getInFlightStepMeta, openExecutionDetail, submitWorkflowReview, resetWorkspacePools };
	`);

	const workspaceStore = { activeWorkspaceId: 1 };
	const canConfigure = ref(true);
	const activeExecution = ref(null);
	const execDetailVisible = ref(false);
	const reviewNote = ref('');
	const reviewSubmitting = ref(false);
	const teams = ref([]);
	const members = ref([]);
	const channels = ref([]);
	const aiProviders = ref([]);
	const outboundConnectors = ref([]);
	const statusPages = ref([]);
	const workflows = ref([]);
	const wfTotal = ref(0);
	const executions = ref([]);
	const execTotal = ref(0);
	const metaPoolErrors = ref([]);
	const remotePoolLoading = { channels: false, aiProviders: false, connectors: false, statusPages: false };

	const warnings = [];
	const successes = [];
	const ElMessage = {
		warning: (m) => warnings.push(m),
		success: (m) => successes.push(m),
	};
	let confirmImpl = async () => 'confirm';
	const confirmPrompts = [];
	const ElMessageBox = {
		confirm: (msg) => {
			confirmPrompts.push(msg);
			return confirmImpl(msg);
		},
	};

	const getExecHandlers = {};
	const resolveCalls = [];
	const workflowsApi = {
		getExecution: (id) => getExecHandlers[id](),
		resolveReview: async (id, data) => {
			resolveCalls.push({ id, data });
			return { id, status: 'pending', enqueued: true };
		},
	};
	const fetchExecutions = async () => {};

	const factory = new Function(
		'workspaceStore',
		'canConfigure',
		'activeExecution',
		'execDetailVisible',
		'reviewNote',
		'reviewSubmitting',
		'teams',
		'members',
		'channels',
		'aiProviders',
		'outboundConnectors',
		'statusPages',
		'workflows',
		'wfTotal',
		'executions',
		'execTotal',
		'metaPoolErrors',
		'remotePoolLoading',
		'ElMessage',
		'ElMessageBox',
		'workflowsApi',
		'fetchExecutions',
		jsCode
	);
	const { getInFlightStepMeta, openExecutionDetail, submitWorkflowReview, resetWorkspacePools } = factory(
		workspaceStore,
		canConfigure,
		activeExecution,
		execDetailVisible,
		reviewNote,
		reviewSubmitting,
		teams,
		members,
		channels,
		aiProviders,
		outboundConnectors,
		statusPages,
		workflows,
		wfTotal,
		executions,
		execTotal,
		metaPoolErrors,
		remotePoolLoading,
		ElMessage,
		ElMessageBox,
		workflowsApi,
		fetchExecutions
	);

	// 1) Nested in_flight_step_json.step extraction
	const meta = getInFlightStepMeta({
		in_flight_step_json: {
			idempotency_key: 'k-nested',
			step: { id: 's1', type: 'send_notification', name: '通知值班群' },
		},
	});
	assert.equal(meta.name, '通知值班群');
	assert.equal(meta.type, 'send_notification');
	assert.equal(meta.idempotency_key, 'k-nested');

	// 2) Out-of-order detail race: request 1 (slow), request 2 (fast) -> open confirm on 2 -> 1 resolves late -> confirm!
	const d1 = deferred();
	const d2 = deferred();
	const dConfirm = deferred();
	getExecHandlers[1] = () => d1.promise;
	getExecHandlers[2] = () => d2.promise;
	confirmImpl = () => dConfirm.promise;

	const p1 = openExecutionDetail({ id: 1 });
	const p2 = openExecutionDetail({ id: 2 });
	d2.resolve({
		id: 2,
		workflow_name: 'WF-2',
		status: 'needs_review',
		review_version: 2,
		in_flight_step_json: { idempotency_key: 'k2', step: { id: 's2', type: 'send_notification', name: 'Step-2' } },
	});
	await p2;
	assert.equal(activeExecution.value.id, 2);

	const pSubmit = submitWorkflowReview('retry_step');
	// Record 1 resolves LATE while confirm dialog is open
	d1.resolve({
		id: 1,
		workflow_name: 'WF-1',
		status: 'needs_review',
		review_version: 1,
		in_flight_step_json: { idempotency_key: 'k1', step: { id: 's1', type: 'send_notification', name: 'Step-1' } },
	});
	await p1;
	assert.equal(activeExecution.value.id, 2, 'Late record 1 MUST NOT overwrite record 2');

	dConfirm.resolve('confirm');
	await pSubmit;
	assert.equal(resolveCalls.length, 1);
	assert.equal(resolveCalls[0].id, 2, 'Must submit to record 2, NEVER record 1');
	assert.equal(resolveCalls[0].data.expected_step_key, 'k2');
	assert.equal(resolveCalls[0].data.expected_review_version, 2);
	assert.ok(confirmPrompts[0].includes('#2'));

	// 3) Workspace switch while confirm dialog is open MUST cancel submit cleanly
	const dConfirm2 = deferred();
	confirmImpl = () => dConfirm2.promise;
	activeExecution.value = {
		id: 2,
		workflow_name: 'WF-2',
		status: 'needs_review',
		review_version: 2,
		in_flight_step_json: { idempotency_key: 'k2', step: { id: 's2', type: 'send_notification', name: 'Step-2' } },
	};
	const pSubmitSwitch = submitWorkflowReview('confirm_succeeded');
	workspaceStore.activeWorkspaceId = 99;
	resetWorkspacePools();
	dConfirm2.resolve('confirm');
	await pSubmitSwitch;
	assert.equal(resolveCalls.length, 1, 'Workspace switch during confirm must cancel API submission');
}

// =========================================================================
// Test 6: Round 6 #09 — StatusPage scheduled maintenance update & truthful toast
// =========================================================================
async function testStatusPageScheduledUpdateAndToast() {
	const script = extractScriptSetup('web/src/views/bubusentry/statuspage/StatusPageNoticesTab.vue');
	const fnOpen = extractFunctionSource(script, 'openAddNoticeUpdate');
	const fnSubmit = extractFunctionSource(script, 'submitNoticeUpdate');
	const jsCode = transpileTs(`
		${fnOpen}
		${fnSubmit}
		return { openAddNoticeUpdate, submitNoticeUpdate };
	`);

	const updatingNotice = ref(null);
	const updateDialogVisible = ref(false);
	const selectedPageId = ref(10);
	const updateForm = {
		status: 'investigating',
		message: '',
		sync_component_status: true,
		notify_subscribers: true,
	};
	const toasts = [];
	const ElMessage = {
		warning: (m) => toasts.push({ level: 'warning', m }),
		success: (m) => toasts.push({ level: 'success', m }),
	};
	const apiCalls = [];
	let nextApiResp = {
		subscriber_delivery: {
			publish_version: 2,
			queued: 0,
			task_enqueued: null,
			enqueue_error: '',
			sent: 0,
			failed: 0,
		},
	};
	const statusPageApi = {
		addNoticeUpdate: async (id, payload) => {
			apiCalls.push({ id, payload });
			return nextApiResp;
		},
	};
	const fetchDetails = async () => {};

	const { zh: mergedZhDict } = loadMergedBubuDicts();
	const factory = new Function(
		'updatingNotice',
		'updateDialogVisible',
		'selectedPageId',
		'updateForm',
		'ElMessage',
		'statusPageApi',
		'fetchDetails',
		't',
		jsCode
	);
	const { openAddNoticeUpdate, submitNoticeUpdate } = factory(
		updatingNotice,
		updateDialogVisible,
		selectedPageId,
		updateForm,
		ElMessage,
		statusPageApi,
		fetchDetails,
		createLookupT(mergedZhDict)
	);

	// 1) Scheduled published notice keeps 'scheduled' status by default & notify=false gives truthful toast
	openAddNoticeUpdate({ id: 42, status: 'scheduled', is_published: true, revision: 3 });
	assert.equal(updateForm.status, 'scheduled', 'Scheduled maintenance must stay scheduled by default');
	updateForm.message = '维护窗口顺延 30 分钟';
	updateForm.notify_subscribers = false;
	await submitNoticeUpdate();
	assert.equal(apiCalls[0].payload.status, 'scheduled');
	assert.equal(apiCalls[0].payload.notify_subscribers, false);
	assert.ok(toasts[0].m.includes('未勾选推送'), `Expected honest non-notify toast, got: ${toasts[0].m}`);

	// 2) Published notice with real backend payload `{publish_version, queued: 3, task_enqueued: true, sent: 0}`
	openAddNoticeUpdate({ id: 42, status: 'investigating', is_published: true, revision: 4 });
	assert.equal(updateForm.status, 'investigating');
	updateForm.message = '已定位根因';
	updateForm.notify_subscribers = true;
	nextApiResp = {
		subscriber_delivery: {
			publish_version: 3,
			queued: 3,
			task_enqueued: true,
			enqueue_error: '',
			sent: 0,
			failed: 0,
		},
	};
	await submitNoticeUpdate();
	assert.equal(toasts[1].level, 'success');
	assert.ok(toasts[1].m.includes('3 个订阅者'), `Expected queued count toast, got: ${toasts[1].m}`);

	// 3) Broker unavailable (`queued: 2, task_enqueued: false`) displays warning instead of false success
	openAddNoticeUpdate({ id: 42, status: 'monitoring', is_published: true, revision: 5 });
	updateForm.message = '观察恢复中';
	updateForm.notify_subscribers = true;
	nextApiResp = {
		subscriber_delivery: {
			publish_version: 4,
			queued: 2,
			task_enqueued: false,
			enqueue_error: 'redis timeout',
			sent: 0,
			failed: 0,
		},
	};
	await submitNoticeUpdate();
	assert.equal(toasts[2].level, 'warning');
	assert.ok(toasts[2].m.includes('2 条投递记录'), `Expected broker degraded warning, got: ${toasts[2].m}`);

	// 4) Draft notice defaults notify_subscribers=false and reports draft saved without subscriber push
	openAddNoticeUpdate({ id: 43, status: 'investigating', is_published: false, revision: 1 });
	assert.equal(updateForm.notify_subscribers, false);
	updateForm.message = '内部草稿补充';
	await submitNoticeUpdate();
	assert.ok(toasts[3].m.includes('未推送订阅者'), `Expected draft toast, got: ${toasts[3].m}`);
}

// =========================================================================
// Test 7: Architecture Convergence — upgrade.ts & useScopedRequest.ts
// =========================================================================
async function testUpgradeVersionCheckAndScopedRequest() {
	// 1) upgrade.ts: resolveVersionUrl & parseVersionResponse (never undefinedversion-build, rejects HTML SPA fallback)
	const upgradeSrc = fs.readFileSync(path.join(repoRoot, 'web/src/utils/upgrade.ts'), 'utf8');
	const fnResolveUrl = extractFunctionSource(upgradeSrc, 'resolveVersionUrl');
	const fnParseResp = extractFunctionSource(upgradeSrc, 'parseVersionResponse');
	const upgradeJs = transpileTs(`
		const VERSION_FILE_NAME = 'version-build';
		const META_ENV = {};
		${fnResolveUrl}
		${fnParseResp}
		return { resolveVersionUrl, parseVersionResponse };
	`);
	const { resolveVersionUrl, parseVersionResponse } = new Function(upgradeJs)();

	// Missing VITE_PUBLIC_PATH & BASE_URL must still produce '/version-build?t=...' (NEVER 'undefinedversion-build')
	const fallbackUrl = resolveVersionUrl({}, 1700000000);
	assert.equal(fallbackUrl, '/version-build?t=1700000000');
	assert.ok(!fallbackUrl.includes('undefined'), 'URL must never contain undefined');
	assert.equal(resolveVersionUrl({ BASE_URL: '/bubusentry' }, 123), '/bubusentry/version-build?t=123');
	assert.equal(resolveVersionUrl({ VITE_PUBLIC_PATH: '/ops/' }, 456), '/ops/version-build?t=456');

	// Rejects SPA HTML fallback, 404, non-string, and overly long bodies; accepts valid version token
	assert.equal(
		parseVersionResponse({
			status: 200,
			headers: { 'content-type': 'text/html; charset=utf-8' },
			data: '<!doctype html><html><body>SPA</body></html>',
		}),
		null
	);
	assert.equal(
		parseVersionResponse({ status: 200, headers: {}, data: '<html>fallback</html>' }),
		null
	);
	assert.equal(parseVersionResponse({ status: 404, headers: {}, data: 'Not Found' }), null);
	assert.equal(
		parseVersionResponse({ status: 200, headers: { 'content-type': 'text/plain' }, data: '2026.12.13-abc123\n' }),
		'2026.12.13-abc123'
	);

	// 2) useScopedRequest.ts: scope switch & newer request generation invalidate stale tokens
	const scopedSrc = fs
		.readFileSync(path.join(repoRoot, 'web/src/composables/useScopedRequest.ts'), 'utf8')
		.replace(/\bexport\s+(?=function|interface|type|const)/g, '');
	const scopedJs = transpileTs(`
		${scopedSrc}
		return { useScopedRequest };
	`);
	const { useScopedRequest } = new Function(scopedJs)();

	let activeWs = 1;
	const guard = useScopedRequest(() => activeWs);
	const t1 = guard.begin();
	assert.equal(guard.isCurrent(t1), true);
	const t2 = guard.begin();
	assert.equal(guard.isCurrent(t1), false, 'Older generation token must become stale');
	assert.equal(guard.isCurrent(t2), true);
	activeWs = 2;
	assert.equal(guard.isCurrent(t2), false, 'Scope change must invalidate active token even before invalidate()');
	const t3 = guard.begin();
	assert.equal(guard.isCurrent(t3), true);
	guard.invalidate();
	assert.equal(guard.isCurrent(t3), false, 'Explicit invalidate() must invalidate active token');
}

// =========================================================================
// Test 8 (Sprint 17.1): Metadata-driven Notification & War Room UI supports
// brand-new MockIMPlugin without any hardcoded vendor channel_type lists.
// =========================================================================
async function testPluginMetadataDrivenNotificationsAndWarRoomUI() {
	const notifScript = extractScriptSetup('web/src/views/bubusentry/notifications/index.vue');
	const fnAccent = extractFunctionSource(notifScript, 'getChannelAccent');
	const fnCallback = extractFunctionSource(notifScript, 'getChannelCallbackMeta');
	const fnBuildIdentForm = extractFunctionSource(notifScript, 'buildIdentityFormMap');
	const fnBuildIdentSubmit = extractFunctionSource(notifScript, 'buildIdentitySubmitMap');
	const notifJs = transpileTs(`
		${fnAccent}
		${fnCallback}
		${fnBuildIdentForm}
		${fnBuildIdentSubmit}
		return { getChannelAccent, getChannelCallbackMeta, buildIdentityFormMap, buildIdentitySubmitMap };
	`);

	const pluginMap = ref({
		mock_im: {
			channel_type: 'mock_im',
			name: 'MockIM 协同机器人',
			mode: 'long_connection',
			accent_color: '#10B981',
			badge: 'MockIM 长连接',
			icon: 'robot',
			callback_url_template: '/api/v1/callbacks/mock-im/{channel_id}/',
			callback_label: 'MockIM 回调 URL',
			capabilities: ['warroom', 'warroom_create_group'],
		},
		email: {
			channel_type: 'email',
			name: 'SMTP 邮件',
			mode: 'stateless',
			accent_color: '#7C3AED',
			badge: 'SMTP 邮件',
			icon: 'mail',
			callback_url_template: '',
			callback_label: '',
			capabilities: ['push_email'],
		},
	});
	const getBaseURL = (p) => `https://bubu.example.com${p}`;
	const passthroughBadge = (_fam, _type, fallback) => fallback || '';
	const passthroughCbLabel = (_fam, _type, fallback) => fallback || '';
	const {
		getChannelAccent,
		getChannelCallbackMeta,
		buildIdentityFormMap,
		buildIdentitySubmitMap,
	} = new Function('pluginMap', 'getBaseURL', 'pluginBadge', 'pluginCallbackLabel', notifJs)(
		pluginMap,
		getBaseURL,
		passthroughBadge,
		passthroughCbLabel
	);

	assert.deepEqual(getChannelAccent('mock_im', 'long_connection'), { color: '#10B981', badge: 'MockIM 长连接' });
	assert.deepEqual(getChannelCallbackMeta({ id: 42, channel_type: 'mock_im' }), {
		label: 'MockIM 回调 URL',
		url: 'https://bubu.example.com/api/v1/callbacks/mock-im/42/',
	});
	assert.equal(getChannelCallbackMeta({ id: 7, channel_type: 'email' }), null);

	// Metadata-driven personal identity form works with newly registered MockIM provider
	const dynamicProviders = [
		{ provider: 'wecom', label: '企业微信 UserID', legacy_field: 'wecom_userid', accent_color: '#059669' },
		{ provider: 'mock_im', label: 'MockIM UserID', legacy_field: '', accent_color: '#10B981' },
	];
	const formMap = buildIdentityFormMap(dynamicProviders, {
		wecom_userid: 'wx_01',
		external_identities: { wecom: 'wx_01', mock_im: 'mock_u_99' },
	});
	assert.deepEqual(formMap, { wecom: 'wx_01', mock_im: 'mock_u_99' });
	assert.deepEqual(
		buildIdentitySubmitMap(dynamicProviders, { wecom: '  ', mock_im: ' mock_u_100 ' }),
		{ wecom: '', mock_im: 'mock_u_100' }
	);

	// Metadata-driven admin user IM tags in system/user/index.vue support MockIM without hardcoded vendor lists
	const userScript = extractScriptSetup('web/src/views/system/user/index.vue');
	const fnBound = extractFunctionSource(userScript, 'getUserBoundIdentities');
	const userJs = transpileTs(`
		${fnBound}
		return { getUserBoundIdentities };
	`);
	const identityProvidersRef = ref(dynamicProviders);
	const passthroughImLabel = (_prov, fallback) => fallback || _prov || '';
	const passthroughImShort = (_prov, fallback) => fallback || _prov || '';
	const { getUserBoundIdentities } = new Function(
		'identityProviders',
		'imIdentityProviderLabel',
		'imIdentityProviderShortLabel',
		userJs
	)(identityProvidersRef, passthroughImLabel, passthroughImShort);
	const tags = getUserBoundIdentities({
		wecom_userid: '',
		external_identities: { mock_im: 'mock_u_100' },
	});
	assert.equal(tags.length, 1);
	assert.equal(tags[0].provider, 'mock_im');
	assert.equal(tags[0].uid, 'mock_u_100');

	const incWarroomTs = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/incidents/useIncidentWarroom.ts'),
		'utf8'
	);
	const fnHasCap = extractFunctionSource(incWarroomTs, 'hasChannelCapability');
	const fnWrLabel = extractFunctionSource(incWarroomTs, 'warroomChannelOptionLabel');
	const fnWrUnbound = extractFunctionSource(incWarroomTs, 'isWarRoomUnbound');
	const fnWrRecovery = extractFunctionSource(incWarroomTs, 'buildWarRoomRecoveryPayload');
	const incJs = transpileTs(`
		${fnHasCap}
		${fnWrLabel}
		${fnWrUnbound}
		${fnWrRecovery}
		return { hasChannelCapability, warroomChannelOptionLabel, isWarRoomUnbound, buildWarRoomRecoveryPayload };
	`);
	const { zh: mergedZhDict, en: mergedEnDict } = loadMergedBubuDicts();
	const {
		hasChannelCapability,
		warroomChannelOptionLabel,
		isWarRoomUnbound,
		buildWarRoomRecoveryPayload,
	} = new Function('t', incJs)(createLookupT(mergedZhDict));
	const { warroomChannelOptionLabel: warroomChannelOptionLabelEn } = new Function('t', incJs)(
		createLookupT(mergedEnDict)
	);

	const mockAutoCh = {
		id: 1,
		name: 'MockIM 作战群',
		channel_type: 'mock_im',
		is_active: true,
		plugin_capabilities: ['warroom', 'warroom_create_group'],
	};
	const mockBoundCh = {
		id: 2,
		name: 'MockIM 绑定群',
		channel_type: 'mock_im_lite',
		is_active: true,
		plugin_capabilities: ['warroom'],
	};
	const emailCh = {
		id: 3,
		name: 'SMTP 邮件',
		channel_type: 'email',
		is_active: true,
		plugin_capabilities: ['push_email'],
	};
	assert.equal(hasChannelCapability(mockAutoCh, 'warroom'), true);
	assert.equal(hasChannelCapability(emailCh, 'warroom'), false);
	assert.ok(warroomChannelOptionLabel(mockAutoCh).includes('自动创建独立新群'));
	assert.ok(warroomChannelOptionLabel(mockBoundCh).includes('推送至已绑定群聊'));
	assert.ok(warroomChannelOptionLabelEn({ ...mockAutoCh, name: 'MockIM Room' }).includes('Auto-create dedicated group'));
	assert.ok(warroomChannelOptionLabelEn({ ...mockBoundCh, name: 'MockIM Bound' }).includes('Push to bound group'));

	// War Room explicit recovery controls (WR-03)
	assert.equal(isWarRoomUnbound({ channel: 5, chat_id: 'wr_123456' }), true);
	assert.equal(isWarRoomUnbound({ channel: 5, chat_id: 'oc_real_group' }), false);
	assert.equal(isWarRoomUnbound({ channel: null, chat_id: 'wr_123456' }), false);
	assert.deepEqual(buildWarRoomRecoveryPayload({ channel: 5, chat_id: 'wr_123456' }, 'retry_create_group'), {
		channel_id: 5,
		retry_create_group: true,
		fallback_to_bound_chat: false,
	});
	assert.deepEqual(buildWarRoomRecoveryPayload({ channel: 5, chat_id: 'wr_123456' }, 'fallback_to_bound_chat'), {
		channel_id: 5,
		retry_create_group: false,
		fallback_to_bound_chat: true,
	});
}

// =========================================================================
// Test 9 (Sprint 18): Structured AI Evidence Report helpers block unverified
// citations from navigation and render degradation/source labels accurately.
// =========================================================================
async function testSprint18EvidenceReportAndCitationGuard() {
	const panelScript = extractScriptSetup('web/src/components/bubusentry/AiDiagnosisPanel.vue');
	const fnHasEv = extractFunctionSource(panelScript, 'hasStructuredEvidence');
	const fnResolveRoute = extractFunctionSource(panelScript, 'resolveEvidenceCitationRoute');
	const panelJs = transpileTs(`
		${fnHasEv}
		${fnResolveRoute}
		return { hasStructuredEvidence, resolveEvidenceCitationRoute };
	`);
	const { hasStructuredEvidence, resolveEvidenceCitationRoute } = new Function(panelJs)();

	assert.equal(hasStructuredEvidence(null), false);
	assert.equal(hasStructuredEvidence({ schema_version: 1, facts: [], inferences: [], unverified_gaps: [], stats: {} }), false);
	assert.equal(
		hasStructuredEvidence({
			schema_version: 1,
			facts: [{ summary: 'Alert triggered', refs: [] }],
			inferences: [],
			unverified_gaps: [],
			stats: {},
		}),
		true
	);

	// Verified internal ref navigates to route_path + route_query
	assert.deepEqual(
		resolveEvidenceCitationRoute({
			ref_type: 'alert',
			ref_id: 42,
			verified: true,
			label: '告警 #42',
			route_path: '/bubusentry/alerts',
			route_query: { alert_id: '42' },
		}),
		{ path: '/bubusentry/alerts', query: { alert_id: '42' } }
	);
	// Unverified / fabricated ref MUST return null (never navigate)
	assert.equal(
		resolveEvidenceCitationRoute({
			ref_type: 'alert',
			ref_id: 999999,
			verified: false,
			label: 'alert:#999999（未核验）',
			route_path: '/bubusentry/alerts',
			route_query: { alert_id: '999999' },
		}),
		null
	);
	assert.equal(resolveEvidenceCitationRoute(null), null);

	// AiEvidenceReportCard degradation & gap source helpers
	const cardScript = extractScriptSetup('web/src/components/bubusentry/AiEvidenceReportCard.vue');
	const fnAlertType = extractFunctionSource(cardScript, 'alertTypeForDegradation');
	const fnSourceLabel = extractFunctionSource(cardScript, 'sourceLabel');
	const fnOpenCitation = extractFunctionSource(cardScript, 'openCitation');
	const cardJs = transpileTs(`
		${fnAlertType}
		${fnSourceLabel}
		${fnOpenCitation}
		return { alertTypeForDegradation, sourceLabel, openCitation };
	`);
	const { zh: mergedZhDict, en: mergedEnDict } = loadMergedBubuDicts();
	const pushedRoutes = [];
	const mockRouter = { push: (target) => pushedRoutes.push(target) };
	const { alertTypeForDegradation, sourceLabel, openCitation } = new Function('router', 't', cardJs)(
		mockRouter,
		createLookupT(mergedZhDict)
	);
	const { sourceLabel: sourceLabelEn } = new Function('router', 't', cardJs)(mockRouter, createLookupT(mergedEnDict));

	assert.equal(alertTypeForDegradation({ severity: 'warning' }), 'warning');
	assert.equal(alertTypeForDegradation({ severity: 'error' }), 'error');
	assert.equal(alertTypeForDegradation({ severity: 'info' }), 'info');
	assert.equal(sourceLabel('tool_degraded'), '工具不可用/超时');
	assert.equal(sourceLabel('citation_guard'), '引用核验拦截');
	assert.equal(sourceLabel('context_gap'), '上下文缺失');
	assert.equal(sourceLabel('model'), '待核查');
	assert.equal(sourceLabelEn('tool_degraded'), 'Tool Degraded / Timeout');
	assert.equal(sourceLabelEn('citation_guard'), 'Citation Guard Blocked');

	openCitation({ verified: false, route_path: '/bubusentry/alerts', route_query: { alert_id: '999' } });
	assert.equal(pushedRoutes.length, 0, 'Unverified citation must never trigger router.push');
	openCitation({ verified: true, route_path: '/bubusentry/changes', route_query: { change_id: '7' } });
	assert.deepEqual(pushedRoutes, [{ path: '/bubusentry/changes', query: { change_id: '7' } }]);

	// MarkdownView inline & block rendering + XSS safety on AI diagnosis evidence snippets
	const mdScript = extractScriptSetup('web/src/components/bubusentry/MarkdownView.vue');
	const mdJs = transpileTs(`
		${extractFunctionSource(mdScript, 'escapeHtml')}
		${extractFunctionSource(mdScript, 'renderInline')}
		${extractFunctionSource(mdScript, 'isTableSeparator')}
		${extractFunctionSource(mdScript, 'splitTableRow')}
		${extractFunctionSource(mdScript, 'parseMarkdown')}
		return { renderInline, parseMarkdown };
	`);
	const { renderInline, parseMarkdown } = new Function(mdJs)();

	const renderedInf = renderInline('**推断（非事实）** 置信度**中高**，涉及 `max_open=20` 与 `up{job=~".*pay.*"}`。');
	assert.ok(renderedInf.includes('<strong>推断（非事实）</strong>'), `Expected bold parsed, got: ${renderedInf}`);
	assert.ok(renderedInf.includes('<strong>中高</strong>'), `Expected second bold parsed, got: ${renderedInf}`);
	assert.ok(renderedInf.includes('<code class="md-inline-code">max_open=20</code>'), `Expected code parsed, got: ${renderedInf}`);
	assert.ok(
		renderedInf.includes('<code class="md-inline-code">up{job=~&quot;.*pay.*&quot;}</code>'),
		`Expected PromQL asterisks inside backticks protected, got: ${renderedInf}`
	);
	assert.ok(!renderedInf.includes('**'), `No raw ** markers should remain: ${renderedInf}`);

	const renderedBoldWithCode = renderInline('**查询 `prom_list_targets` 失败** 并校验 <script>alert(1)</script> [bad](javascript:alert(1))');
	assert.ok(renderedBoldWithCode.includes('<strong>查询 <code class="md-inline-code">prom_list_targets</code> 失败</strong>'));
	assert.ok(!renderedBoldWithCode.includes('<script>'), 'XSS script tag must be escaped');
	assert.ok(!renderedBoldWithCode.includes('href="javascript:'), 'Unsafe javascript: link must be blocked');

	const renderedBlock = parseMarkdown('### 处置建议\n- **立即执行**：检查 `max_open=20`');
	assert.ok(renderedBlock.includes('<h3 class="md-h md-h3">处置建议</h3>'));
	assert.ok(renderedBlock.includes('<li><strong>立即执行</strong>：检查 <code class="md-inline-code">max_open=20</code></li>'));

	// AiEvidenceReportCard must render all 3 sections through MarkdownView instead of raw mustache text
	const cardFull = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/AiEvidenceReportCard.vue'), 'utf8');
	assert.ok(!cardFull.includes('{{ f.summary }}'), 'AiEvidenceReportCard facts must not render raw unparsed {{ f.summary }}');
	assert.ok(!cardFull.includes('{{ inf.text }}'), 'AiEvidenceReportCard inferences must not render raw unparsed {{ inf.text }}');
	assert.ok(!cardFull.includes('{{ gap.text }}'), 'AiEvidenceReportCard gaps must not render raw unparsed {{ gap.text }}');
	assert.ok(cardFull.includes(':content="f.summary"'), 'AiEvidenceReportCard facts must render via MarkdownView');
	assert.ok(cardFull.includes(':content="inf.text"'), 'AiEvidenceReportCard inferences must render via MarkdownView');
	assert.ok(cardFull.includes(':content="gap.text"'), 'AiEvidenceReportCard gaps must render via MarkdownView');

	// AiDiagnosisPanel must NOT short-circuit output_markdown / showRawMarkdown / failed alert via AiEvidenceReportCard v-if="!editingRun"
	const panelFull = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/AiDiagnosisPanel.vue'), 'utf8');
	assert.ok(
		!/<AiEvidenceReportCard[\s\S]{0,160}v-if="!editingRun"[\s\S]{0,160}\/>\s*(?:<!--[^>]*-->\s*)*<el-alert[\s\S]{0,120}v-else-if="activeRun\.status === 'failed'"/.test(
			panelFull
		),
		'AiDiagnosisPanel must not chain v-else-if after <AiEvidenceReportCard v-if="!editingRun" />'
	);
	assert.ok(
		panelFull.includes('v-if="activeRun.output_markdown && showRawMarkdown"'),
		'AiDiagnosisPanel must render raw markdown cleanly when showRawMarkdown is toggled'
	);

	// aiops/runs.vue drawer must hide structured card when switching to raw markdown mode
	const runsFull = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/aiops/runs.vue'), 'utf8');
	assert.ok(
		runsFull.includes('v-if="!drawerEditing && !drawerShowRaw"'),
		'aiops/runs.vue must hide AiEvidenceReportCard when drawerShowRaw is active'
	);

	// Sprint 18.4: 4px spacing & concentric radius tokens + responsive FocusDetailDrawer + progressive disclosure
	const modernScss = fs.readFileSync(path.join(repoRoot, 'web/src/theme/bubusentry-modern.scss'), 'utf8');
	assert.ok(modernScss.includes('--ah-space-1: 4px;'), 'bubusentry-modern.scss must define 4px spacing scale');
	assert.ok(
		modernScss.includes('--ah-radius-card-inner: calc(var(--ah-radius-lg) - var(--ah-space-1));'),
		'bubusentry-modern.scss must define concentric nested radius token'
	);
	assert.ok(modernScss.includes('.el-drawer.ah-focus-drawer'), 'bubusentry-modern.scss must style .ah-focus-drawer');
	assert.ok(modernScss.includes('.el-drawer.ah-sub-drawer'), 'bubusentry-modern.scss must style .ah-sub-drawer');
	assert.ok(modernScss.includes('width: 100vw !important;'), 'Drawers must fall back to 100vw on narrow mobile screens');

	// AiEvidenceReportCard pickDefaultTab prioritizes inferences -> facts -> gaps
	const fnPickTab = extractFunctionSource(cardScript, 'pickDefaultTab');
	const pickDefaultTab = new Function(transpileTs(`${fnPickTab}\nreturn pickDefaultTab;`))();
	assert.equal(pickDefaultTab({ inferences: [{ text: 'a' }], facts: [{ summary: 'b', refs: [] }], unverified_gaps: [] }), 'inferences');
	assert.equal(pickDefaultTab({ inferences: [], facts: [{ summary: 'b', refs: [] }], unverified_gaps: [{ text: 'c' }] }), 'facts');
	assert.equal(pickDefaultTab({ inferences: [], facts: [], unverified_gaps: [{ text: 'c' }] }), 'gaps');

	// AiDiagnosisPanel & aiops/runs.vue must drill down Tool Trace & Context Snapshot in secondary ah-sub-drawer
	assert.ok(panelFull.includes('class="ah-sub-drawer"'), 'AiDiagnosisPanel must place tool trace & snapshot in secondary drawer');
	assert.ok(panelFull.includes('trace-summary-strip'), 'AiDiagnosisPanel must show compact single-line trace summary strip');
	assert.ok(panelFull.includes("viewMode === 'structured'"), 'AiDiagnosisPanel must separate structured brief from full report');
	assert.ok(runsFull.includes('class="ah-sub-drawer"'), 'aiops/runs.vue must place tool trace & snapshot in secondary drawer');

	// TDZ guard: activeRun must be declared BEFORE any watch()/computed() that reads activeRun in AiDiagnosisPanel.vue
	const activeRunDeclIdx = panelScript.indexOf('const activeRun = computed');
	const activeRunWatchIdx = panelScript.indexOf('() => activeRun.value?.id');
	const activeTraceStatsIdx = panelScript.indexOf('const activeTraceStats = computed');
	assert.ok(activeRunDeclIdx > 0, 'AiDiagnosisPanel.vue must declare activeRun');
	assert.ok(
		activeRunDeclIdx < activeRunWatchIdx && activeRunDeclIdx < activeTraceStatsIdx,
		'AiDiagnosisPanel.vue must declare activeRun before watch/computed references (prevents TDZ ReferenceError on drawer mount)'
	);

	// Same TDZ guard for aiops/runs.vue hasDrawerStructuredEvidence before drawerShowRaw
	const runsScript = extractScriptSetup('web/src/views/bubusentry/aiops/runs.vue');
	assert.ok(
		runsScript.indexOf('const hasDrawerStructuredEvidence = computed') < runsScript.indexOf('const drawerShowRaw = computed'),
		'aiops/runs.vue must declare hasDrawerStructuredEvidence before drawerShowRaw'
	);

	// Real Vue 3 setup execution smoke test for AiDiagnosisPanel.vue (catches any synchronous TDZ/ReferenceError on mount)
	const { createRequire: createReq2 } = await import('node:module');
	const webReq2 = createReq2(path.join(repoRoot, 'web/package.json'));
	const RealVue2 = webReq2('vue');
	const panelBodyNoImports = panelScript
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/withDefaults\(\s*defineProps<[\s\S]*?>\(\),\s*(\{[\s\S]*?\})\s*\)/, '($1)')
		.replace(/defineEmits<[\s\S]*?>\(\)/, '(() => {})')
		.replace(/defineExpose\([\s\S]*?\);?/, '');
	const runPanelSetup = new Function(
		'computed',
		'onMounted',
		'ref',
		'watch',
		'useRouter',
		'useI18n',
		'ElMessage',
		'ElMessageBox',
		'aiopsApi',
		'formatDateTime',
		transpileTs(panelBodyNoImports)
	);
	runPanelSetup(
		RealVue2.computed,
		() => {},
		RealVue2.ref,
		RealVue2.watch,
		() => ({ push: () => {} }),
		() => ({ t: (k) => k }),
		{ success: () => {}, warning: () => {}, error: () => {} },
		{ confirm: async () => {} },
		{
			listProviders: async () => ({ results: [] }),
			readiness: async () => null,
			listRuns: async () => ({ results: [] }),
			runbooksForTarget: async () => ({ results: [] }),
		},
		(v) => String(v || '')
	);

	// Incidents & Live Alerts must use FocusDetailDrawer instead of permanent narrow split detail panes
	const incFull = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/incidents/index.vue'), 'utf8');
	const alertsFull = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/index.vue'), 'utf8');
	assert.ok(incFull.includes('<FocusDetailDrawer'), 'incidents/index.vue must use FocusDetailDrawer');
	assert.ok(!incFull.includes('<div class="split-body">'), 'incidents/index.vue must replace permanent split-body with full-width list + drawer');
	assert.ok(alertsFull.includes('<FocusDetailDrawer'), 'alerts/index.vue must use FocusDetailDrawer');
	assert.ok(!alertsFull.includes('<main class="pane-detail">'), 'alerts/index.vue must replace permanent right pane-detail with FocusDetailDrawer');
	assert.ok(alertsFull.includes('facetsCollapsed'), 'alerts/index.vue must support collapsible label facets');
}

// =========================================================================
// Test 10 (IN-03): Metadata-driven Integrations UI supports brand-new 9th
// plugin with custom auth mode & multi-field credentials, preserves explicit
// card preset, and leaves plain Create unchosen without defaulting to any vendor.
// =========================================================================
async function testIntegrationsMetadataDrivenUIAndCreateSelection() {
	const script = extractScriptSetup('web/src/views/bubusentry/integrations/IntegrationFormDialog.vue');
	const indexScript = extractScriptSetup('web/src/views/bubusentry/integrations/index.vue');
	const fnResolvePreset = extractFunctionSource(script, 'resolveCreateAdapterSelection');
	const fnAuthModes = extractFunctionSource(script, 'getAdapterAuthModes');
	const fnSelectedAuth = extractFunctionSource(script, 'getSelectedAuthModeSpec');
	const fnActiveFields = extractFunctionSource(script, 'getActiveConfigFields');
	const fnIsSens = extractFunctionSource(script, 'isSensitiveField');
	const fnHasCap = extractFunctionSource(indexScript, 'hasAdapterCapability');
	const fnInitCfg = extractFunctionSource(script, 'initAuthConfigState');
	const fnResetAdapter = extractFunctionSource(script, 'resetConfigForAdapterSwitch');
	const fnResetAuthMode = extractFunctionSource(script, 'resetConfigForAuthModeSwitch');
	const fnBuildPayload = extractFunctionSource(script, 'buildIntegrationSubmitPayload');

	const js = transpileTs(`
		${fnResolvePreset}
		${fnAuthModes}
		${fnSelectedAuth}
		${fnActiveFields}
		${fnIsSens}
		${fnHasCap}
		${fnInitCfg}
		${fnResetAdapter}
		${fnResetAuthMode}
		${fnBuildPayload}
		return {
			resolveCreateAdapterSelection,
			getAdapterAuthModes,
			getSelectedAuthModeSpec,
			getActiveConfigFields,
			isSensitiveField,
			hasAdapterCapability,
			initAuthConfigState,
			resetConfigForAdapterSwitch,
			resetConfigForAuthModeSwitch,
			buildIntegrationSubmitPayload,
		};
	`);
	const {
		resolveCreateAdapterSelection,
		getAdapterAuthModes,
		getSelectedAuthModeSpec,
		getActiveConfigFields,
		hasAdapterCapability,
		initAuthConfigState,
		resetConfigForAdapterSwitch,
		resetConfigForAuthModeSwitch,
		buildIntegrationSubmitPayload,
	} = new Function(js)();

	// 1. Plain create button passes undefined or MouseEvent -> MUST stay empty (no hardcoded prometheus / first item / webhook)
	assert.equal(resolveCreateAdapterSelection(undefined), '');
	assert.equal(resolveCreateAdapterSelection({ type: 'click' }), '');
	assert.equal(resolveCreateAdapterSelection('   '), '');
	// Clicking a plugin card passes explicit adapter_type -> preserved verbatim
	assert.equal(resolveCreateAdapterSelection('vault_sig_monitor'), 'vault_sig_monitor');

	// 2. Brand-new 9th plugin metadata with custom auth mode + multi-field credentials
	const ninthMeta = {
		adapter_type: 'vault_sig_monitor',
		display_name: 'VaultSig 监控',
		icon_key: 'shield',
		default_auth_mode: 'vault_hmac_ts',
		config_schema: [
			{ key: 'region', label: '区域', field_type: 'text', default: 'cn-shanghai' },
		],
		auth_modes: [
			{
				key: 'vault_hmac_ts',
				label: 'VaultSig 签名',
				requires_secret: false,
				builtin: false,
				config_fields: [
					{ key: 'app_id', label: 'App ID', field_type: 'text', required: true },
					{ key: 'signing_key', label: 'Signing Key', field_type: 'password', required: true, sensitive: true },
					{ key: 'secondary_token', label: '备用口令', field_type: 'password', required: false, sensitive: true },
				],
			},
			{
				key: 'token_header',
				label: 'Token Header',
				requires_secret: true,
				builtin: true,
				config_fields: [],
			},
		],
	};

	assert.equal(getAdapterAuthModes(ninthMeta).length, 2);
	const customSpec = getSelectedAuthModeSpec(ninthMeta, 'vault_hmac_ts');
	assert.equal(customSpec.requires_secret, false);
	const fields = getActiveConfigFields(ninthMeta, 'vault_hmac_ts');
	assert.deepEqual(fields.map((f) => f.key), ['region', 'app_id', 'signing_key', 'secondary_token']);

	// 3. Edit initialization masks existing secrets and keeps input drafts blank
	const editInit = initAuthConfigState(
		fields,
		{ region: 'cn-beijing', app_id: 'app-1', signing_key: 'vaul****9999', secondary_token: 'sec_****8888' },
		true
	);
	assert.equal(editInit.values.region, 'cn-beijing');
	assert.equal(editInit.values.app_id, 'app-1');
	assert.equal(editInit.values.signing_key, '');
	assert.equal(editInit.masked.signing_key, 'vaul****9999');

	// 4. Submit payload in edit mode omits unchanged/masked secrets & forwards explicit clear_auth_config_keys
	const editPayload = buildIntegrationSubmitPayload(
		{
			name: 'Prod VaultSig',
			description: '',
			adapter_type: 'vault_sig_monitor',
			auth_mode: 'vault_hmac_ts',
			auth_config: { region: 'cn-beijing', app_id: 'app-1', signing_key: '', secondary_token: '' },
			clear_auth_config_keys: ['secondary_token'],
			rate_limit_rpm: 600,
			auto_resolve_minutes: 0,
			webhook_url: '',
			secret: 'should_not_be_sent_when_requires_secret_false',
			is_active: true,
		},
		fields,
		true,
		false
	);
	assert.deepEqual(editPayload.auth_config, { region: 'cn-beijing', app_id: 'app-1' });
	assert.deepEqual(editPayload.clear_auth_config_keys, ['secondary_token']);
	assert.equal('secret' in editPayload, false, 'Shared secret must not be sent when mode requires_secret=false');

	// 5. IN-02a frontend scoping: switching adapters NEVER carries over same-name credentials
	const betaMeta = {
		adapter_type: 'beta_plain',
		display_name: 'Beta Plain',
		icon_key: 'webhook',
		default_auth_mode: 'token_header',
		capabilities: ['webhook_ingest'],
		config_schema: [{ key: 'signing_key', label: 'Plain Key', field_type: 'text', required: true }],
		auth_modes: [{ key: 'token_header', label: 'Token Header', requires_secret: true, config_fields: [] }],
	};
	const switchedAdapter = resetConfigForAdapterSwitch(betaMeta);
	assert.equal(switchedAdapter.auth_mode, 'token_header');
	assert.equal(switchedAdapter.values.signing_key, '');
	assert.deepEqual(switchedAdapter.masked, {});

	// Switching auth_mode on the SAME adapter carries adapter-level `region` but NEVER old mode secrets
	const switchedMode = resetConfigForAuthModeSwitch(
		ninthMeta,
		'vault_hmac_ts',
		'token_header',
		{ region: 'cn-beijing', app_id: 'app-1', signing_key: 'raw-secret' },
		{ signing_key: 'vaul****9999' },
		true
	);
	assert.deepEqual(switchedMode.values, { region: 'cn-beijing' });
	assert.deepEqual(switchedMode.masked, {});

	// IN-02a R2: When old mode overrides public text field `code` as password, switching to mode using
	// public text `code` MUST NOT carry `code` over (while still preserving unconflicted `region`)
	const modeOverrideMeta = {
		adapter_type: 'mode_override_ui',
		display_name: 'Mode Override UI',
		icon_key: 'shield',
		default_auth_mode: 'token_header',
		capabilities: ['webhook_ingest', 'dry_run'],
		config_schema: [
			{ key: 'region', label: '区域', field_type: 'text', required: true },
			{ key: 'code', label: '公共码', field_type: 'text', required: true },
		],
		auth_modes: [
			{
				key: 'token_header',
				label: 'Token Header',
				requires_secret: true,
				config_fields: [{ key: 'code', label: '私密口令', field_type: 'password', required: true }],
			},
			{
				key: 'token_query',
				label: 'Token Query',
				requires_secret: true,
				config_fields: [],
			},
		],
	};
	const switchBackToPublic = resetConfigForAuthModeSwitch(
		modeOverrideMeta,
		'token_header',
		'token_query',
		{ region: 'cn-south', code: 'typed-secret' },
		{ code: 'type****cret' },
		true
	);
	assert.equal(switchBackToPublic.values.region, 'cn-south');
	assert.equal(switchBackToPublic.values.code, '');
	assert.deepEqual(switchBackToPublic.masked, {});

	const switchPublicToSecret = resetConfigForAuthModeSwitch(
		modeOverrideMeta,
		'token_query',
		'token_header',
		{ region: 'cn-south', code: 'plain-public-code' },
		{},
		true
	);
	assert.equal(switchPublicToSecret.values.region, 'cn-south');
	assert.equal(switchPublicToSecret.values.code, '');
	assert.deepEqual(switchPublicToSecret.masked, {});

	// 5b. IN-03c: Optional adapter-wide password field across auth_mode switch keeps server mask,
	// unsaved draft input, and explicit clear flags strictly separate across all 5 scenarios.
	const { zh: mergedZhDict } = loadMergedBubuDicts();
	const mockT = createLookupT(mergedZhDict);
	const fullVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/integrations/IntegrationFormDialog.vue'), 'utf8');
	const fnHandleModeChange = extractFunctionSource(script, 'handleAuthModeChange');
	const placeholderExpr = fullVue.match(/:placeholder="([^"]*?secretSavedPlaceholder[^"]*)"/)[1];
	const evalPlaceholder = new Function(
		'form',
		'field',
		'isSameEditScope',
		't',
		'pluginFieldPlaceholder',
		'pluginFieldLabel',
		`return (${placeholderExpr});`
	);
	const switchHandlerJs = transpileTs(`
		${fnAuthModes}
		${fnSelectedAuth}
		${fnActiveFields}
		${fnIsSens}
		${fnInitCfg}
		${fnResetAuthMode}
		${fnBuildPayload}
		${fnHandleModeChange}
		handleAuthModeChange(form.auth_mode);
		return buildIntegrationSubmitPayload(
			form,
			getActiveConfigFields(selectedAdapter.value, form.auth_mode),
			Boolean(editingId.value && form.adapter_type === editingOriginAdapter.value),
			true
		);
	`);
	const runModeSwitchFlow = new Function(
		'form',
		'selectedAdapter',
		'editingId',
		'editingOriginAdapter',
		'lastSelectedAuthMode',
		'editingOriginAuthMode',
		switchHandlerJs
	);
	const sharedField = { key: 'shared', field_type: 'password', label: '共享凭证', required: false };
	const sharedAdapter = {
		adapter_type: 'shared_pw_adapter',
		config_schema: [sharedField],
		auth_modes: [{ key: 'token_header' }, { key: 'token_query' }],
	};
	const unsavedDraft = 'synthetic-unsaved-marker';
	const r3Scenarios = [
		// [name, serverMasked, typedDraft, clearKeys, isEdit]
		['new-control', {}, unsavedDraft, [], false],
		['saved-control', { shared: 'old****mask' }, '', [], true],
		['edit-empty', {}, unsavedDraft, [], true],
		['edit-replace', { shared: 'old****mask' }, unsavedDraft, [], true],
		['edit-clear', { shared: 'old****mask' }, '', ['shared'], true],
	];
	for (const [scenarioName, maskedInit, typedDraft, clearedInit, isEdit] of r3Scenarios) {
		const formState = {
			name: 'Probe',
			description: '',
			adapter_type: 'shared_pw_adapter',
			auth_mode: 'token_query',
			webhook_url: '',
			secret: '',
			is_active: true,
			rate_limit_rpm: 600,
			auto_resolve_minutes: 0,
			auth_config: { shared: typedDraft },
			masked_auth_config: { ...maskedInit },
			clear_auth_config_keys: [...clearedInit],
		};
		const submitData = runModeSwitchFlow(
			formState,
			{ value: sharedAdapter },
			{ value: isEdit ? 1 : null },
			{ value: isEdit ? 'shared_pw_adapter' : '' },
			{ value: 'token_header' },
			{ value: isEdit ? 'token_header' : '' }
		);
		const phText = evalPlaceholder(
			formState,
			sharedField,
			isEdit,
			mockT,
			(_fam, _type, _key, fb) => fb || '',
			(_fam, _type, key, fb) => fb || key
		);
		assert.equal(phText.includes(unsavedDraft), false, `${scenarioName}: unsaved draft must never appear in saved placeholder`);
		assert.equal(submitData.auth_config.shared === unsavedDraft, Boolean(typedDraft), `${scenarioName}: typed draft submission mismatch`);
		assert.equal(Boolean(submitData.clear_auth_config_keys?.includes('shared')), clearedInit.length > 0, `${scenarioName}: clear flag mismatch`);
	}

	// 6. IN-02b / IN-03 capability gating on table rows
	const capMap = {
		only_ingest: { ...betaMeta, adapter_type: 'only_ingest', capabilities: ['webhook_ingest'] },
		only_preview: { ...betaMeta, adapter_type: 'only_preview', capabilities: ['dry_run'] },
	};
	assert.equal(hasAdapterCapability({ adapter_type: 'only_ingest' }, capMap, 'webhook_ingest'), true);
	assert.equal(hasAdapterCapability({ adapter_type: 'only_ingest' }, capMap, 'dry_run'), false);
	assert.equal(hasAdapterCapability({ adapter_type: 'only_preview' }, capMap, 'dry_run'), true);
	assert.equal(hasAdapterCapability({ adapter_type: 'only_preview' }, capMap, 'webhook_ingest'), false);
}

// =========================================================================
// Test 11 (Sprint 18.1): Minimal Topbar, 3-state Appearance (Light/Dark/System),
// Bilingual Menu Resolution, and Reusable <AppearanceLocaleControls /> across
// Main Console Topbar, Login Page, and Public Status Page.
// =========================================================================
async function testSprint181AppearanceLocaleAndTopbarControls() {
	// 1. Transpile & execute actual pure helpers from web/src/utils/appearance.ts
	const appearanceRaw = fs.readFileSync(path.join(repoRoot, 'web/src/utils/appearance.ts'), 'utf8');
	const appearanceNoImports = appearanceRaw
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+(type|interface)\s+[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+/g, '');
	const appearanceJs = transpileTs(`
		${appearanceNoImports}
		return {
			APPEARANCE_STORAGE_KEY,
			LOCALE_STORAGE_KEY,
			normalizeAppearanceMode,
			normalizeAppLocale,
			resolveIsDark,
			readStoredAppearance,
			readStoredLocale,
			appearanceMode,
			resolvedIsDark,
			currentLocale,
			setAppearanceMode,
			setAppLocale,
			initAppearanceAndLocale,
			disposeAppearanceListener,
		};
	`);

	const storageMap = new Map();
	const mockStorage = {
		getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
		setItem: (k, v) => storageMap.set(k, String(v)),
	};
	const mediaListeners = [];
	let mockPrefersDark = false;
	const mockWindow = {
		localStorage: mockStorage,
		matchMedia: (query) => ({
			media: query,
			get matches() {
				return mockPrefersDark;
			},
			addEventListener: (_evt, cb) => mediaListeners.push(cb),
			removeEventListener: (_evt, cb) => {
				const idx = mediaListeners.indexOf(cb);
				if (idx >= 0) mediaListeners.splice(idx, 1);
			},
		}),
	};
	const rootClasses = new Set();
	const rootAttrs = new Map();
	const mockDocument = {
		documentElement: {
			lang: 'zh-CN',
			style: { colorScheme: '' },
			classList: {
				toggle: (cls, force) => (force ? rootClasses.add(cls) : rootClasses.delete(cls)),
				contains: (cls) => rootClasses.has(cls),
			},
			setAttribute: (k, v) => rootAttrs.set(k, v),
			removeAttribute: (k) => rootAttrs.delete(k),
		},
	};
	const mockThemeConfig = { isIsDark: false, globalI18n: 'zh-cn' };
	const mockI18n = { global: { locale: { value: 'zh-cn' }, t: (k) => k } };
	let titleRefreshCount = 0;

	const apFactory = new Function(
		'ref',
		'pinia',
		'useThemeConfig',
		'i18n',
		'other',
		'window',
		'document',
		appearanceJs
	);
	const ap = apFactory(
		ref,
		{},
		() => ({ themeConfig: mockThemeConfig }),
		mockI18n,
		{ useTitle: () => { titleRefreshCount += 1; } },
		mockWindow,
		mockDocument
	);

	// Default is system + zh-cn
	assert.equal(ap.readStoredAppearance(mockStorage), 'system');
	assert.equal(ap.readStoredLocale(mockStorage), 'zh-cn');
	assert.equal(ap.resolveIsDark('light', true), false);
	assert.equal(ap.resolveIsDark('dark', false), true);
	assert.equal(ap.resolveIsDark('system', true), true);
	assert.equal(ap.resolveIsDark('system', false), false);

	// Init under light OS -> light DOM, then OS flips to dark (macOS Auto sunset) -> dark DOM + themeConfig.isIsDark=true
	ap.initAppearanceAndLocale();
	assert.equal(rootClasses.has('dark'), false);
	assert.equal(rootAttrs.has('data-theme'), false);
	assert.equal(mockThemeConfig.isIsDark, false);
	assert.equal(mediaListeners.length, 1);

	mockPrefersDark = true;
	mediaListeners[0]({ matches: true });
	assert.equal(rootClasses.has('dark'), true, 'system mode must switch to dark on matchMedia change');
	assert.equal(rootAttrs.get('data-theme'), 'dark');
	assert.equal(mockDocument.documentElement.style.colorScheme, 'dark');
	assert.equal(mockThemeConfig.isIsDark, true, 'logo dark toggle relies on themeConfig.isIsDark');

	// Explicit light overrides dark OS and persists
	ap.setAppearanceMode('light');
	assert.equal(storageMap.get(ap.APPEARANCE_STORAGE_KEY), 'light');
	assert.equal(rootClasses.has('dark'), false);
	assert.equal(mockThemeConfig.isIsDark, false);
	mediaListeners[0]({ matches: true });
	assert.equal(rootClasses.has('dark'), false, 'explicit light must ignore OS dark change');

	// Locale switch zh-cn <-> en persists, updates html.lang, i18n, and refreshes title
	ap.setAppLocale('en');
	assert.equal(storageMap.get(ap.LOCALE_STORAGE_KEY), 'en');
	assert.equal(mockI18n.global.locale.value, 'en');
	assert.equal(mockDocument.documentElement.lang, 'en');
	assert.equal(mockThemeConfig.globalI18n, 'en');
	assert.equal(titleRefreshCount, 1);
	ap.disposeAppearanceListener();
	assert.equal(mediaListeners.length, 0);

	// 2. Execute actual menuI18n.ts resolver for sidebar & TagsView bilingual mapping
	const menuRaw = fs.readFileSync(path.join(repoRoot, 'web/src/utils/menuI18n.ts'), 'utf8');
	const menuNoImports = menuRaw
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+interface\s+[\s\S]*?\}\s*/gm, '')
		.replace(/\bexport\s+/g, '');
	const menuJs = transpileTs(`
		${menuNoImports}
		return { MENU_PATH_I18N, resolveMenuTitle };
	`);
	const menuMod = new Function('i18n', menuJs)(mockI18n);
	assert.equal(menuMod.resolveMenuTitle({ path: '/bubusentry/alerts', meta: { title: '实时告警台' } }, undefined, 'en'), 'Live Alerts');
	assert.equal(menuMod.resolveMenuTitle({ path: '/bubusentry/alerts', meta: { title: '实时告警台' } }, undefined, 'zh-cn'), '实时告警台');
	assert.equal(menuMod.resolveMenuTitle({ path: '/bubusentry/incidents', meta: { title: '故障响应中心' } }, undefined, 'en'), 'Incidents');
	assert.equal(menuMod.resolveMenuTitle({ path: '/bubusentry/aiops/runs', meta: { title: 'AI 研判与评测' } }, undefined, 'en'), 'AI Runs & Evals');
	assert.equal(menuMod.resolveMenuTitle({ path: '/home', meta: { title: '概览看板' } }, undefined, 'en'), 'Workbench');
	assert.equal(menuMod.resolveMenuTitle({ path: '/bubusentry/analytics', meta: { title: '治理与报表' } }, undefined, 'en'), 'Analytics & Reports');
	// P2-3: Admin custom menu rename MUST be preserved in both Chinese and English
	assert.equal(menuMod.resolveMenuTitle({ path: '/user', meta: { title: '用户管理' } }, undefined, 'en'), 'Users');
	assert.equal(menuMod.resolveMenuTitle({ path: '/user', meta: { title: '人员目录' } }, undefined, 'zh-cn'), '人员目录');
	assert.equal(menuMod.resolveMenuTitle({ path: '/user', meta: { title: '人员目录' } }, undefined, 'en'), '人员目录');

	// P2-3 declarative route catalog contract: EVERY route in APP_ROUTE_CATALOG MUST translate to English without CJK fallback
	const catalogSrc = fs.readFileSync(path.join(repoRoot, 'web/src/router/appRouteCatalog.ts'), 'utf8');
	const catalogEntries = [...catalogSrc.matchAll(/path:\s*'([^']+)'[\s\S]{0,220}?makeMeta\('([^']+)'/g)].map((m) => ({
		path: m[1],
		name: m[2],
	}));
	assert.ok(catalogEntries.length >= 30, `Expected >=30 declarative routes in appRouteCatalog.ts, got ${catalogEntries.length}`);
	const untranslatedMenus = [];
	for (const item of catalogEntries) {
		const enTitle = menuMod.resolveMenuTitle({ path: item.path, meta: { title: item.name } }, undefined, 'en');
		if (/[\u4e00-\u9fff]/.test(enTitle)) {
			untranslatedMenus.push(`${item.path} (${item.name} -> ${enTitle})`);
		}
	}
	assert.deepEqual(untranslatedMenus, [], `Declarative catalog routes fell back to Chinese in English mode: ${untranslatedMenus.join(', ')}`);

	// P2-6: Scoped sidebar collapse persistence without dumping full themeConfig
	const breadcrumbVue = fs.readFileSync(path.join(repoRoot, 'web/src/layout/navBars/breadcrumb/breadcrumb.vue'), 'utf8');
	assert.equal(breadcrumbVue.includes("Local.set('themeConfig'"), false, 'breadcrumb.vue must not dump entire themeConfig');
	assert.equal(breadcrumbVue.includes('setSidebarCollapsed'), true, 'breadcrumb.vue must persist collapse via setSidebarCollapsed');
	const logoVue = fs.readFileSync(path.join(repoRoot, 'web/src/layout/logo/index.vue'), 'utf8');
	assert.equal(logoVue.includes('setSidebarCollapsed'), true, 'logo/index.vue must persist collapse via setSidebarCollapsed');
	assert.equal(logoVue.includes('header-logo-dark.png'), false, 'logo/index.vue must not use white-edged opaque header-logo-dark.png');
	assert.equal(logoVue.includes('logo-mark-circle.png'), true, 'logo/index.vue must use transparent logo-mark-circle.png with theme-aware typography');

	// P2-1: TS module augmentation isolated in vue-ui.d.ts (top-level import 'vue') & $ui registered before mount
	const globalDts = fs.readFileSync(path.join(repoRoot, 'web/src/types/global.d.ts'), 'utf8');
	assert.equal(globalDts.includes("declare module 'vue'"), false, 'global.d.ts must NOT shadow vue module exports');
	const vueUiDts = fs.readFileSync(path.join(repoRoot, 'web/src/types/vue-ui.d.ts'), 'utf8');
	assert.equal(/^\s*import\s+['"]vue['"]/.test(vueUiDts), true, 'vue-ui.d.ts must start with top-level import "vue"');
	const mainTsCheck = fs.readFileSync(path.join(repoRoot, 'web/src/main.ts'), 'utf8');
	assert.ok(
		mainTsCheck.indexOf('globalProperties.$ui = uiText') > 0 &&
			mainTsCheck.indexOf('globalProperties.$ui = uiText') < mainTsCheck.indexOf(".mount('#app')"),
		'main.ts must register $ui before app.mount("#app")'
	);

	// P2-4: statuspage/public.vue stable grouping (empty group != explicit "核心服务") & dynamic status/title preservation
	const pubScript = extractScriptSetup('web/src/views/bubusentry/statuspage/public.vue');
	const fnBuildGroups = extractFunctionSource(pubScript, 'buildComponentGroups');
	const groupsMod = new Function(
		transpileTs(`const DEFAULT_GROUP_KEY = '__default_group__'; ${fnBuildGroups} return { buildComponentGroups };`)
	)();
	const sampleComps = [
		{ id: 1, name: 'API', group_name: '' },
		{ id: 2, name: 'DB', group_name: '核心服务' },
	];
	const zhGroups = groupsMod.buildComponentGroups(sampleComps, '默认分组');
	const enGroups = groupsMod.buildComponentGroups(sampleComps, 'Default Group');
	assert.equal(zhGroups.length, 2, 'Empty group and explicit 核心服务 must stay separate in Chinese');
	assert.equal(enGroups.length, 2, 'Empty group and explicit 核心服务 must stay separate in English');
	assert.deepEqual(
		zhGroups.map((g) => g.groupKey),
		enGroups.map((g) => g.groupKey),
		'Group keys must stay stable across locale switches'
	);
	const otherTs = fs.readFileSync(path.join(repoRoot, 'web/src/utils/other.ts'), 'utf8');
	assert.equal(otherTs.includes("path.startsWith('/status/')"), true, 'useTitle must not clobber custom public status page title');

	// P2-4 extra: exhaustive NoticeStatus (including scheduled) + distinguish 404 vs network_error
	assert.equal(pubScript.includes('Record<NoticeStatus, string>'), true, 'noticeStatusText must exhaustively type Record<NoticeStatus, string>');
	const fnNoticeStatus = extractFunctionSource(pubScript, 'noticeStatusText');
	const zhDictTmp = new Function(transpileTs(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/zh-cn.ts'), 'utf8').replace('export default', 'return')))();
	const enDictTmp = new Function(transpileTs(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/en.ts'), 'utf8').replace('export default', 'return')))();
	const lookupT = (dictObj) => (key) => {
		const parts = key.replace(/^message\./, '').split('.');
		let cur = dictObj;
		for (const p of parts) cur = cur?.[p];
		return cur ?? key;
	};
	const noticeModEn = new Function('t', transpileTs(`${fnNoticeStatus} return { noticeStatusText };`))(lookupT(enDictTmp));
	for (const st of ['investigating', 'identified', 'monitoring', 'resolved', 'scheduled']) {
		const out = noticeModEn.noticeStatusText(st, '中文回退');
		assert.equal(/[\u4e00-\u9fff]/.test(out), false, `NoticeStatus "${st}" must translate cleanly in English, got "${out}"`);
	}
	assert.equal(noticeModEn.noticeStatusText('scheduled', '计划维护'), 'Scheduled');
	assert.equal(pubScript.includes("status === 404 || status === 410"), true, 'public.vue must isolate 404/410 from temporary network/5xx errors');
	assert.equal(pubScript.includes("kind: 'network_error'"), true, 'public.vue must expose network_error state with retry action');

	// P2-5: Login account form disables auto-validation on rule change & login/index.vue binds siteBg
	const accountVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/login/component/account.vue'), 'utf8');
	assert.equal(accountVue.includes(':validate-on-rule-change="false"'), true, 'account.vue must disable validate-on-rule-change');
	assert.equal(accountVue.includes('@validate="onFieldValidate"'), true, 'account.vue must track invalid fields to refresh only active errors');
	const loginIdxVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/login/index.vue'), 'utf8');
	assert.equal(
		loginIdxVue.includes('siteBg.value || (isDarkMode.value ? loginBgDark : loginBg)'),
		true,
		'login/index.vue must bind custom siteBg fallback to theme-aware loginBgDark / loginBg'
	);
	assert.equal(
		fs.existsSync(path.join(repoRoot, 'web/src/assets/brand/login-bg-dark.jpeg')),
		true,
		'Native dark-mode login illustration web/src/assets/brand/login-bg-dark.jpeg must exist'
	);
	assert.equal(
		loginIdxVue.includes(".login-container.is-dark"),
		true,
		'login/index.vue must apply scoped dark-mode card and typography contrast via reactive isDarkMode class'
	);

	// 3. Structural contract checks: legacy broken topbar controls removed & unified component reused in 3 surfaces
	const userVue = fs.readFileSync(path.join(repoRoot, 'web/src/layout/navBars/breadcrumb/user.vue'), 'utf8');
	assert.equal(userVue.includes('AppearanceLocaleControls'), true, 'Topbar must mount unified AppearanceLocaleControls');
	assert.equal(userVue.includes('onComponentSizeChange'), false, 'Legacy TT component size switcher must be removed');
	assert.equal(userVue.includes('onSearchClick'), false, 'Legacy broken menu search icon must be removed');
	assert.equal(userVue.includes('openSetingsDrawer'), false, 'Legacy theme drawer trigger must be removed');
	assert.equal(userVue.includes('zh-tw'), false, 'Traditional Chinese option must be removed');

	const appVue = fs.readFileSync(path.join(repoRoot, 'web/src/App.vue'), 'utf8');
	assert.equal(appVue.includes('initAppearanceAndLocale'), true, 'App.vue must initialize appearance/locale engine');
	assert.equal(appVue.includes('setings.vue'), false, 'App.vue must not mount legacy setings drawer');
	assert.equal(appVue.includes('Local.clear()'), false, 'App.vue must not wipe localStorage on startup');

	const loginVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/login/index.vue'), 'utf8');
	assert.equal(loginVue.includes('AppearanceLocaleControls'), true, 'Login page must reuse AppearanceLocaleControls');

	const publicStatusVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/statuspage/public.vue'), 'utf8');
	assert.equal(publicStatusVue.includes('AppearanceLocaleControls'), true, 'Public status page must reuse AppearanceLocaleControls');

	const indexHtml = fs.readFileSync(path.join(repoRoot, 'web/index.html'), 'utf8');
	assert.equal(indexHtml.includes('bubusentry_appearance_mode'), true, 'index.html must include anti-FOUC appearance script');

	const modernScss = fs.readFileSync(path.join(repoRoot, 'web/src/theme/bubusentry-modern.scss'), 'utf8');
	assert.equal(modernScss.includes('html.dark'), true, 'bubusentry-modern.scss must define html.dark tokens');
	assert.equal(modernScss.includes('code:not(pre code):not(.jsoneditor-preview)'), true, 'bubusentry-modern.scss must style inline <code> globally (covering teleported dialogs/drawers)');
	assert.equal(modernScss.includes('--el-color-primary: var(--bubu-sentry-navy, #1b2a4a) !important'), false, ':root must not lock --el-color-primary with !important');

	// 4. Phase 2 coverage guard: all top-level BubuSentry pages have bilingual locale support and zero hardcoded white page-surface locks
	const phase2Pages = [
		'web/src/views/bubusentry/home/index.vue',
		'web/src/views/bubusentry/analytics/index.vue',
		'web/src/views/bubusentry/alerts/index.vue',
		'web/src/views/bubusentry/incidents/index.vue',
		'web/src/views/bubusentry/aiops/runs.vue',
		'web/src/views/bubusentry/changes/index.vue',
		'web/src/views/bubusentry/topology/index.vue',
		'web/src/views/bubusentry/postmortems/index.vue',
		'web/src/views/bubusentry/statuspage/index.vue',
		'web/src/views/bubusentry/statuspage/public.vue',
		'web/src/views/bubusentry/oncall/index.vue',
		'web/src/views/bubusentry/enrichments/index.vue',
		'web/src/views/bubusentry/silences/index.vue',
		'web/src/views/bubusentry/inhibits/index.vue',
		'web/src/views/bubusentry/routing/index.vue',
		'web/src/views/bubusentry/workflows/index.vue',
		'web/src/views/bubusentry/runbooks/index.vue',
		'web/src/views/bubusentry/aiops/config.vue',
		'web/src/views/bubusentry/aiops/providers.vue',
		'web/src/views/bubusentry/hub/index.vue',
		'web/src/views/bubusentry/integrations/index.vue',
		'web/src/views/bubusentry/heartbeats/index.vue',
		'web/src/views/bubusentry/notifications/index.vue',
		'web/src/views/bubusentry/cmdb/index.vue',
		'web/src/views/bubusentry/openplatform/index.vue',
		'web/src/views/bubusentry/workspaces/index.vue',
		'web/src/views/bubusentry/identity/index.vue',
	];
	for (const rel of phase2Pages) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		assert.equal(
			raw.includes('useI18n') || raw.includes('currentLocale'),
			true,
			`${rel} must subscribe to useI18n or currentLocale for bilingual UI`
		);
		const styleMatch = raw.match(/<style\b[^>]*>([\s\S]*?)<\/style>/);
		if (styleMatch) {
			const hasRawLightBg = /background(?:-color)?:\s*#(?:fff|ffffff|fffbfa|fff7ed|fffbeb|fef2f2|fee2e2|fef3c7|f0fdf4|eff6ff|f5f3ff|eef2ff|f6f7f9|f8fafc)\s*(?:!important)?\s*;/i.test(styleMatch[1]);
			assert.equal(hasRawLightBg, false, `${rel} style must use paired semantic var(--ah-*) instead of hardcoded light/pastel background`);
		}
		const rawChineseCol = /<el-table-column\b[^>]*\slabel="[^"]*[\u4e00-\u9fff][^"]*"/.test(raw);
		assert.equal(rawChineseCol, false, `${rel} must localize all <el-table-column> labels via $ui() or bilingual expression`);
	}

	// 6. Sprint 18.2: vue-i18n key parity (zh-cn vs en), zero unused dead keys, TagManagementTab permissions & copy,
	//    System CRUD zero hardcoded Chinese, P1 no default_password in frontend, paired tint contrast, and real tsc check.
	const zhDict = new Function(transpileTs(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/zh-cn.ts'), 'utf8').replace('export default', 'return')))();
	const enDict = new Function(transpileTs(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/en.ts'), 'utf8').replace('export default', 'return')))();
	function collectKeys(obj, prefix = '') {
		const keys = [];
		for (const [k, v] of Object.entries(obj)) {
			const full = prefix ? `${prefix}.${k}` : k;
			if (v && typeof v === 'object' && !Array.isArray(v)) keys.push(...collectKeys(v, full));
			else keys.push(full);
		}
		return keys.sort();
	}
	const zhKeys = collectKeys(zhDict);
	const enKeys = collectKeys(enDict);
	assert.deepEqual(zhKeys, enKeys, 'zh-cn.ts and en.ts must have identical key trees');
	assert.equal(zhDict.bubu.tagDialog.createTitle, '新建标签');
	assert.equal(zhDict.bubu.tagDialog.saveBtn, '保存');
	assert.equal(enDict.bubu.tagDialog.createTitle, 'New Tag');
	assert.equal(enDict.bubu.tagDialog.saveBtn, 'Save');

	// Verify zero unused dead keys across web/src
	function walkSrcFiles(dir, out = []) {
		for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
			const full = path.join(dir, ent.name);
			if (ent.isDirectory()) walkSrcFiles(full, out);
			else if (/\.(vue|ts|tsx|js)$/.test(ent.name)) out.push(full);
		}
		return out;
	}
	const allWebSrcFiles = walkSrcFiles(path.join(repoRoot, 'web/src'));
	const combinedSrc = allWebSrcFiles
		.filter((f) => !f.includes(`${path.sep}i18n${path.sep}pages${path.sep}bubusentry${path.sep}`))
		.map((f) => fs.readFileSync(f, 'utf8'))
		.join('\n');
	const deadKeys = zhKeys.filter((k) => !combinedSrc.includes(`message.${k}`) && !combinedSrc.includes(k));
	assert.deepEqual(deadKeys, [], `Found unused dead i18n keys: ${deadKeys.join(', ')}`);

	// TagManagementTab: commercial wording + read-only viewer button & drawer write guard
	const tagTabVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/enrichments/TagManagementTab.vue'), 'utf8');
	const tagBindDrawerVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/enrichments/TagBindAlertsDrawer.vue'), 'utf8');
	assert.equal(tagTabVue.includes('保存并纳管'), false, 'TagManagementTab must not contain internal jargon 保存并纳管');
	assert.equal(tagTabVue.includes('新建 / 纳管标签'), false, 'TagManagementTab must not contain internal jargon 新建 / 纳管标签');
	assert.equal(tagTabVue.includes('class="field-help"'), true, 'TagManagementTab must show persistent helper text outside placeholder');
	assert.equal(
		tagTabVue.includes("canHandle ? t('message.bubu.tagDialog.bindAlertsBtn') : t('message.bubu.tagDialog.viewAlertsBtn')"),
		true,
		'TagManagementTab must show View Alerts for read-only users'
	);
	assert.equal(tagBindDrawerVue.includes('v-if="canHandle" :label="t(\'message.bubu.tagDialog.drawerCandidateTab\')"'), true, 'Read-only users must not see manual bind tab in drawer');

	// P1 frontend guard: no default_password reference in native user pages & systemConfig store strips non-allowlisted keys
	const userIndexVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/index.vue'), 'utf8');
	const userDialogVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/UserFormDialog.vue'), 'utf8');
	const userResetPwdVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/UserResetPasswordDialog.vue'), 'utf8');
	const userImportVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/UserImportDialog.vue'), 'utf8');
	const userImBindingsVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/UserImBindingsDialog.vue'), 'utf8');
	assert.equal(userIndexVue.includes('default_password'), false, 'user/index.vue must never read or display base.default_password');
	assert.equal(userDialogVue.includes('default_password'), false, 'UserFormDialog.vue must never read or display base.default_password');
	assert.equal(userResetPwdVue.includes('default_password'), false, 'UserResetPasswordDialog.vue must never read or display base.default_password');
	assert.equal(userImportVue.includes('default_password'), false, 'UserImportDialog.vue must never read or display base.default_password');
	assert.equal(userImBindingsVue.includes('default_password'), false, 'UserImBindingsDialog.vue must never read or display base.default_password');
	const sysConfigStoreSrc = fs.readFileSync(path.join(repoRoot, 'web/src/stores/systemConfig.ts'), 'utf8');
	const fnSanitizeCfg = extractFunctionSource(sysConfigStoreSrc, 'sanitizePublicSystemConfig');
	const sysCfgMod = new Function(
		transpileTs(`
			const PUBLIC_SYSTEM_CONFIG_KEYS = new Set([
				'base.web_title','base.web_favicon','base.captcha_state',
				'login.site_title','login.site_name','login.site_logo',
				'login.login_background','login.copyright','login.keep_record',
				'login.help_url','login.privacy_url','login.clause_url'
			]);
			${fnSanitizeCfg}
			return { sanitizePublicSystemConfig };
		`)
	)();
	const sanitized = sysCfgMod.sanitizePublicSystemConfig({
		'base.web_title': 'BubuSentry',
		'base.default_password': 'secret',
		'file_storage.aliyun_access_secret': 'oss-key',
	});
	assert.deepEqual(sanitized, { 'base.web_title': 'BubuSentry' }, 'sanitizePublicSystemConfig must strip password and secrets');

	// Zero hardcoded Chinese literals across native system pages & helpers
	const coreSystemFiles = [
		'web/src/utils/systemEnums.ts',
		'web/src/views/system/user/index.vue',
		'web/src/views/system/user/UserFormDialog.vue',
		'web/src/views/system/user/UserResetPasswordDialog.vue',
		'web/src/views/system/user/UserImportDialog.vue',
		'web/src/views/system/user/UserImBindingsDialog.vue',
		'web/src/views/system/dept/index.vue',
		'web/src/views/system/role/index.vue',
		'web/src/views/system/role/RoleFormDialog.vue',
		'web/src/views/system/role/RoleMembersDrawer.vue',
		'web/src/views/system/config/index.vue',
		'web/src/views/system/config/components/formContent.vue',
		'web/src/views/system/config/components/addTabs.vue',
		'web/src/views/system/config/components/addContent.vue',
		'web/src/views/system/config/components/components/crudTable.vue',
		'web/src/views/system/log/loginLog/index.vue',
		'web/src/views/system/log/operationLog/index.vue',
	];
	for (const rel of coreSystemFiles) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const stripped = raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*/g, '').replace(/<!--[\s\S]*?-->/g, '');
		const cjkHits = stripped.match(/[\u4e00-\u9fff]+/g) || [];
		assert.deepEqual(cjkHits, [], `${rel} must have zero hardcoded Chinese user-facing strings, found: ${cjkHits.join(', ')}`);
	}

	// P2-2 paired tint contrast check: ensure no hardcoded dark text (#4f46e5/#dc2626/#581c87) or light hex border
	// co-exists in the same CSS rule with --ah-tint-*-bg / -pill / -soft, and verify dark-mode layered contrast >= 4.5:1
	for (const filePath of allWebSrcFiles.filter((f) => f.endsWith('.vue'))) {
		const txt = fs.readFileSync(filePath, 'utf8');
		if (!txt.includes('--ah-tint-')) continue;
		const styleBlocks = [...txt.matchAll(/<style\b[^>]*>([\s\S]*?)<\/style>/g)].map((m) => m[1]);
		for (const css of styleBlocks) {
			const rules = css.split('}');
			for (const rule of rules) {
				if (!/background(?:-color)?\s*:[^;]*var\(--ah-tint-[a-z-]+-(?:bg|pill|soft)/.test(rule)) continue;
				const decls = rule.split(';').map((s) => s.trim());
				for (const decl of decls) {
					if (decl.includes('var(--')) continue;
					const badColor = decl.match(/^color\s*:\s*#(?:4f46e5|dc2626|581c87|1d4ed8|b91c1c|3730a3)\b/i);
					assert.equal(badColor, null, `${path.relative(repoRoot, filePath)} pairs --ah-tint-* background with hardcoded dark text color: ${decl}`);
					const badBorder = decl.match(/^border(?:-color)?\s*:[^;]*#(?:c7d2fe|dbeafe|e9d5ff|bae6fd|fcd34d)\b/i);
					assert.equal(badBorder, null, `${path.relative(repoRoot, filePath)} pairs --ah-tint-* background with hardcoded light border color: ${decl}`);
				}
			}
		}
	}
	// Compute WCAG contrast for dark-mode .inc-card.assigned-me + .mine-pill layered surface
	function blendRgba(bg, fg, alpha) {
		return [
			bg[0] * (1 - alpha) + fg[0] * alpha,
			bg[1] * (1 - alpha) + fg[1] * alpha,
			bg[2] * (1 - alpha) + fg[2] * alpha,
		];
	}
	function relLum([r, g, b]) {
		const conv = (v) => {
			const s = v / 255;
			return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
		};
		return 0.2126 * conv(r) + 0.7152 * conv(g) + 0.0722 * conv(b);
	}
	const darkCardBg = [17, 24, 39]; // #111827
	const assignedCardBg = blendRgba(darkCardBg, [99, 102, 241], 0.14);
	const minePillBg = blendRgba(assignedCardBg, [99, 102, 241], 0.24);
	const minePillFg = [199, 210, 254]; // #c7d2fe (--ah-tint-indigo-fg in dark mode)
	const contrastRatio = (relLum(minePillFg) + 0.05) / (relLum(minePillBg) + 0.05);
	assert.ok(contrastRatio >= 4.5, `Dark mode .mine-pill layered contrast must be >= 4.5:1, got ${contrastRatio.toFixed(2)}:1`);

	// P2-1 real tsc --noEmit verification: zero TS2589, zero Vue TS2305, zero diagnostics on touched files
	const { execFileSync } = await import('node:child_process');
	let tscOutput = '';
	try {
		tscOutput = execFileSync(path.join(repoRoot, 'web/node_modules/.bin/tsc'), ['--noEmit', '--pretty', 'false'], {
			cwd: path.join(repoRoot, 'web'),
			encoding: 'utf8',
		});
	} catch (err) {
		tscOutput = `${err.stdout || ''}\n${err.stderr || ''}`;
	}
	const tscLines = tscOutput.split(/\r?\n/).filter((l) => /error TS\d+:/.test(l));
	assert.equal(tscLines.filter((l) => l.includes('TS2589')).length, 0, `tsc must have 0 TS2589 diagnostics, got:\n${tscLines.filter((l) => l.includes('TS2589')).join('\n')}`);
	assert.equal(tscLines.filter((l) => l.includes('TS2305') && l.includes("'vue'")).length, 0, 'tsc must have 0 Vue TS2305 diagnostics');
	const touchedTsFiles = [
		'src/main.ts',
		'src/i18n/index.ts',
		'src/stores/systemConfig.ts',
		'src/stores/userInfo.ts',
		'src/stores/workspace.ts',
		'src/utils/appearance.ts',
		'src/utils/bubuDomainI18n.ts',
		'src/utils/menuI18n.ts',
		'src/utils/uiI18n.ts',
		'src/utils/other.ts',
		'src/utils/tools.ts',
		'src/utils/systemEnums.ts',
		'src/router/appRouteCatalog.ts',
		'src/router/appRoutes.ts',
		'src/router/index.ts',
		'src/views/system/user/api.ts',
		'src/views/system/dept/api.ts',
		'src/views/system/role/api.ts',
		'src/views/system/config/api.ts',
		'src/views/system/personal/api.ts',
		'src/views/system/log/loginLog/api.ts',
		'src/views/system/log/operationLog/api.ts',
		'src/views/system/login/authHelper.ts',
		...findModularDictPairs(path.join(repoRoot, 'web/src/i18n/pages/bubusentry')).flatMap((p) => [
			path.relative(path.join(repoRoot, 'web'), p.zh),
			path.relative(path.join(repoRoot, 'web'), p.en),
		]),
	];
	const touchedErrors = tscLines.filter((l) => touchedTsFiles.some((f) => l.startsWith(`${f}(`)));
	assert.deepEqual(touchedErrors, [], `Touched TS/TSX files must have 0 tsc diagnostics:\n${touchedErrors.join('\n')}`);
	// Full-project tsc regression baseline guard (reduced from 25 -> 19 -> 12 -> 0 in Sprint 18.7-01!)
	assert.equal(
		tscLines.length,
		0,
		`Full-project tsc --noEmit must have 0 diagnostics (got ${tscLines.length}):\n${tscLines.join('\n')}`
	);

	// P2-2 native systemEnums bilingual SSR reactivity + REAL vue-i18n + REAL applyLocaleToApp (NO FastCrud, NO 1-step lag!)
	const { createRequire } = await import('node:module');
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const RealVue = webReq('vue');
	const { renderToString } = webReq('vue/server-renderer');
	const VueI18nPkg = webReq('vue-i18n');
	const AsyncValidatorMod = webReq('async-validator');
	const AsyncSchema = AsyncValidatorMod.default || AsyncValidatorMod;

	const zhDomainObj = new Function(
		transpileTs(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/domain/zh-cn.ts'), 'utf8').replace(/export\s+default\s+/, 'return '))
	)();
	const enDomainObj = new Function(
		transpileTs(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/domain/en.ts'), 'utf8').replace(/export\s+default\s+/, 'return '))
	)();
	const realI18n = VueI18nPkg.createI18n({
		legacy: false,
		locale: 'zh-cn',
		fallbackLocale: 'zh-cn',
		messages: {
			'zh-cn': { message: { bubu: { ...zhDict.bubu, ...zhDomainObj.bubu } } },
			en: { message: { bubu: { ...enDict.bubu, ...enDomainObj.bubu } } },
		},
	});

	// Execute REAL appearance.ts applyLocaleToApp alongside REAL vue-i18n so sync watcher ordering is truly tested
	const apRealRaw = fs.readFileSync(path.join(repoRoot, 'web/src/utils/appearance.ts'), 'utf8');
	const apRealNoImports = apRealRaw
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+type\s+[\s\S]*?;\s*/gm, '')
		.replace(/\bexport\s+/g, '');
	const apRealMod = new Function(
		'ref',
		'i18n',
		'pinia',
		'useThemeConfig',
		'other',
		transpileTs(`${apRealNoImports}\nreturn { currentLocale, applyLocaleToApp };`)
	)(
		RealVue.ref,
		realI18n,
		{},
		() => ({ themeConfig: { globalI18n: 'zh-cn', isIsDark: false, isCollapse: false } }),
		{ useTitle: () => {} }
	);

	const enumSrcRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/utils/systemEnums.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+interface\s+[\s\S]*?\n\}/g, '')
		.replace(/\bexport\s+/g, '');
	const enumMod = new Function(
		'i18n',
		transpileTs(`
			${enumSrcRaw}
			return { getGenderOptions, getUserTypeOptions, getActiveStatusOptions, getYesNoOptions, getLoginTypeOptions };
		`)
	)(realI18n);

	async function renderNativeEnumBundle() {
		const app = RealVue.createSSRApp({
			render() {
				const labels = [
					...enumMod.getActiveStatusOptions().map((o) => o.label),
					...enumMod.getGenderOptions().map((o) => o.label),
					...enumMod.getUserTypeOptions().map((o) => o.label),
					...enumMod.getYesNoOptions().map((o) => o.label),
					...enumMod.getLoginTypeOptions().map((o) => o.label),
				];
				return RealVue.h('div', labels.join('|'));
			},
		});
		return await renderToString(app);
	}

	const htmlZh = await renderNativeEnumBundle();
	assert.ok(htmlZh.includes('已启用') && htmlZh.includes('已停用'), `ZH active status mismatch: ${htmlZh}`);
	assert.ok(htmlZh.includes('未知') && htmlZh.includes('男') && htmlZh.includes('女'), `ZH gender mismatch: ${htmlZh}`);
	assert.ok(htmlZh.includes('是') && htmlZh.includes('否'), `ZH yes/no mismatch: ${htmlZh}`);
	assert.ok(htmlZh.includes('普通登录'), `ZH login_type mismatch: ${htmlZh}`);

	// Switch zh-cn -> en via REAL applyLocaleToApp: instant switch with ZERO 1-step lag
	apRealMod.applyLocaleToApp('en', false);
	const htmlEn = await renderNativeEnumBundle();
	assert.ok(htmlEn.includes('Enabled') && htmlEn.includes('Disabled'), `EN active status mismatch: ${htmlEn}`);
	assert.ok(htmlEn.includes('Unknown') && htmlEn.includes('Male') && htmlEn.includes('Female'), `EN gender mismatch: ${htmlEn}`);
	assert.ok(htmlEn.includes('Yes') && htmlEn.includes('No'), `EN yes/no mismatch: ${htmlEn}`);
	assert.ok(htmlEn.includes('Standard Login'), `EN login_type mismatch: ${htmlEn}`);
	assert.equal(/[\u4e00-\u9fff]/.test(htmlEn), false, `EN native enum SSR must not leak CJK: ${htmlEn}`);

	// Switch en -> zh-cn via REAL applyLocaleToApp: instant flip back
	apRealMod.applyLocaleToApp('zh-cn', false);
	const htmlZhBack = await renderNativeEnumBundle();
	assert.ok(htmlZhBack.includes('是') && htmlZhBack.includes('普通登录'), `ZH restore mismatch: ${htmlZhBack}`);
	assert.equal(htmlZhBack.includes('Standard Login'), false);

	// Verify native system pages use shared bilingual systemEnums.ts (replacing FastCrud dict/labelBuilder)
	assert.equal(userIndexVue.includes('getGenderLabel'), true, 'user/index.vue must render gender via systemEnums');
	assert.equal(userIndexVue.includes('getUserTypeLabel'), true, 'user/index.vue must render user_type via systemEnums');
	assert.equal(userDialogVue.includes('getGenderOptions'), true, 'UserFormDialog.vue must use getGenderOptions');
	assert.equal(userDialogVue.includes('getUserTypeOptions'), true, 'UserFormDialog.vue must use getUserTypeOptions');
	const loginLogVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/log/loginLog/index.vue'), 'utf8');
	assert.equal(loginLogVue.includes('getLoginTypeLabel'), true, 'loginLog/index.vue must render login_type via systemEnums');

	// P1-1 & P2-3 frontend secret UX & REAL async-validator checks in formContent.vue + init_systemconfig.json
	const formContentVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/config/components/formContent.vue'), 'utf8');
	assert.equal(formContentVue.includes('type="password"'), true, 'formContent.vue must render password input for sensitive configs');
	assert.equal(formContentVue.includes('clear_value'), true, 'formContent.vue must wire explicit clear_value flag');
	const initCfgJson = JSON.parse(fs.readFileSync(path.join(repoRoot, 'backend/core/system/fixtures/init_systemconfig.json'), 'utf8'));
	const baseCfgGroup = initCfgJson.find((g) => g.key === 'base');
	const defPwdFixture = baseCfgGroup.children.find((c) => c.key === 'default_password');
	assert.deepEqual(defPwdFixture.rule, [], 'init_systemconfig.json default_password must not enforce required rule');

	const fcScript = extractScriptSetup('web/src/views/system/config/components/formContent.vue');
	const resolveRulesMatch = fcScript.match(/const resolveItemRules\s*=\s*\(item:\s*any\)\s*=>\s*\{[\s\S]*?\};/);
	assert.ok(resolveRulesMatch, 'formContent.vue must define resolveItemRules');
	const resolveItemRules = new Function(transpileTs(`${resolveRulesMatch[0]} return resolveItemRules;`))();
	const legacyRequiredRule = [{ required: true, message: '必填项不能为空' }];
	for (const scenario of [
		{ name: 'keep saved secret blank', item: { key: 'default_password', is_sensitive: true, has_value: true, rule: legacyRequiredRule } },
		{ name: 'explicitly clear saved secret', item: { key: 'default_password', is_sensitive: true, has_value: true, rule: legacyRequiredRule } },
		{ name: 'unconfigured secret on clean DB', item: { key: 'default_password', is_sensitive: true, has_value: false, rule: legacyRequiredRule } },
	]) {
		const validator = new AsyncSchema({ default_password: resolveItemRules(scenario.item) });
		await validator.validate({ default_password: '' });
	}
	// Non-sensitive required field still validates as required
	const nonSensValidator = new AsyncSchema({
		site_name: resolveItemRules({ key: 'site_name', is_sensitive: false, has_value: false, rule: legacyRequiredRule }),
	});
	await assert.rejects(() => nonSensValidator.validate({ site_name: '' }), 'Non-sensitive required config must still fail when empty');

	// 5. Phase 3 uiI18n.ts runtime check (reactive zh-cn <-> en switching for table headers & buttons)
	const uiI18nRaw = fs.readFileSync(path.join(repoRoot, 'web/src/utils/uiI18n.ts'), 'utf8');
	const uiI18nNoImports = uiI18nRaw
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+/g, '');
	const uiI18nJs = transpileTs(`
		${uiI18nNoImports}
		return { UI_TEXT_EN, uiText };
	`);
	const localeRef = ref('zh-cn');
	const uiMod = new Function('currentLocale', uiI18nJs)(localeRef);
	assert.equal(uiMod.uiText('规则名称'), '规则名称');
	assert.equal(uiMod.uiText('操作'), '操作');
	localeRef.value = 'en';
	assert.equal(uiMod.uiText('规则名称'), 'Rule Name');
	assert.equal(uiMod.uiText('操作'), 'Actions');
	assert.equal(uiMod.uiText('平均 MTTR'), 'Avg MTTR');
	assert.equal(uiMod.uiText('只读白名单治理'), 'Read-only Allowlist');
	assert.equal(uiMod.uiText('未收录文案', 'Fallback EN'), 'Fallback EN');

	const mainTs = fs.readFileSync(path.join(repoRoot, 'web/src/main.ts'), 'utf8');
	assert.equal(mainTs.includes('globalProperties.$ui = uiText'), true, 'main.ts must register global $ui helper');
}

// =========================================================================
// Test 12 (Sprint 18.3-01): Modular vue-i18n Deep-Merge, Shared Domain Helpers,
// Commercial Copy Redlines, and Zero Hardcoded Chinese / Zero isEn Ternaries
// across Core Response Flow (7 Vue files + all modular dictionary pairs).
// =========================================================================
async function testSprint183CoreFlowModularI18nAndCopyGuard() {
	// 1. Verify i18n/index.ts deepMergeObjects preserves sibling namespaces under message.bubu
	const i18nIndexSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/index.ts'), 'utf8');
	const fnIsPlain = extractFunctionSource(i18nIndexSrc, 'isPlainObject');
	const fnDeepMerge = extractFunctionSource(i18nIndexSrc, 'deepMergeObjects');
	const deepMergeObjects = new Function(transpileTs(`${fnIsPlain}\n${fnDeepMerge}\nreturn deepMergeObjects;`))();
	const mergedSample = deepMergeObjects(
		{ bubu: { alerts: { title: 'A' } } },
		{ bubu: { incidents: { title: 'I' } } }
	);
	assert.deepEqual(mergedSample, { bubu: { alerts: { title: 'A' }, incidents: { title: 'I' } } });

	// 2. Verify ALL BubuSentry Vue files (44) AND ALL System Management files (91+) have ZERO Chinese outside comments,
	//    ZERO isEn/$ui/locale==='en', ZERO banned jargon
	function walkCodeDir(dir, extRe, out = []) {
		for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
			const full = path.join(dir, ent.name);
			if (ent.isDirectory()) walkCodeDir(full, extRe, out);
			else if (extRe.test(ent.name)) out.push(path.relative(repoRoot, full));
		}
		return out;
	}
	const allBubuVueFiles = [
		...walkCodeDir(path.join(repoRoot, 'web/src/components/bubusentry'), /\.vue$/),
		...walkCodeDir(path.join(repoRoot, 'web/src/views/bubusentry'), /\.vue$/),
	].sort();
	assert.ok(allBubuVueFiles.length >= 44, `Expected >= 44 BubuSentry Vue files, got ${allBubuVueFiles.length}`);

	const allSystemFiles = walkCodeDir(path.join(repoRoot, 'web/src/views/system'), /\.(vue|ts|tsx)$/).sort();
	for (const reqFile of [
		'web/src/views/system/user/index.vue',
		'web/src/views/system/dept/index.vue',
		'web/src/views/system/role/index.vue',
		'web/src/views/system/config/index.vue',
		'web/src/views/system/log/loginLog/index.vue',
		'web/src/views/system/log/operationLog/index.vue',
		'web/src/views/system/personal/index.vue',
		'web/src/views/system/login/index.vue',
	]) {
		assert.equal(allSystemFiles.includes(reqFile), true, `Expected active system file in i18n guard: ${reqFile}`);
	}

	const allGuardedFiles = [...allBubuVueFiles, ...allSystemFiles];
	const bannedJargonRe = /(保存并纳管|新建\s*\/\s*纳管|热路径|工业级|零硬编码|某公司|XX\s*支付|XX\s*Tech|商业状态页|商业级状态页|核心支付|订单服务|核心库|核心交易|支付网关|支付接口|收单核心|清结算|每周日凌晨)/g;
	for (const rel of allGuardedFiles) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const stripped = raw
			.replace(/<!--[\s\S]*?-->/g, '')
			.replace(/\/\*[\s\S]*?\*\//g, '')
			.replace(/\/\/.*/g, '');
		const cjkHits = stripped.match(/[\u4e00-\u9fff]+/g) || [];
		assert.deepEqual(cjkHits, [], `${rel} must have 0 hardcoded Chinese outside comments, found: ${cjkHits.slice(0, 8).join(', ')}`);
		const forbiddenBranch = stripped.match(/\bisEn\b|\$ui\(|locale\s*===\s*['"]en['"]/g) || [];
		assert.deepEqual(forbiddenBranch, [], `${rel} must have 0 isEn/$ui/locale==='en' branches, found: ${forbiddenBranch.join(', ')}`);
		const jargonHits = stripped.match(bannedJargonRe) || [];
		assert.deepEqual(jargonHits, [], `${rel} contains banned non-commercial jargon: ${jargonHits.join(', ')}`);
	}

	// Verify statuspage/index.vue commercial form overhaul (no prefilled Chinese subtitle)
	const statusPageIdxRaw = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/statuspage/index.vue'), 'utf8');
	assert.equal(statusPageIdxRaw.includes("subtitle: ''"), true, 'statuspage/index.vue create form must default subtitle to empty string');

	// Dark-mode ink & light-border guard: BubuSentry & System Management views must not use bare dark text or hardcoded light borders
	const bareDarkInkRe = /(?<![a-zA-Z-])color\s*:\s*#(?:0f172a|111827|18181b|1e293b|1f2937|27272a|334155|374151|3f3f46)\b/i;
	const bareLightBorderRe = /border(?:-(?:top|bottom|left|right|color))?\s*:[^;]*#(?:f1f3f6|f4f4f5|eef0f4|e6e8ec|e4e4e7|ebeef5|dcdfe6|d4d4d8)\b/i;
	for (const rel of allBubuVueFiles) {
		const lines = fs.readFileSync(path.join(repoRoot, rel), 'utf8').split('\n');
		const badLines = [];
		lines.forEach((line, idx) => {
			if (line.includes('var(--')) return;
			if (bareDarkInkRe.test(line)) badLines.push(`L${idx + 1}: ${line.trim()}`);
		});
		assert.deepEqual(badLines, [], `${rel} has bare dark text color that disappears in dark mode:\n${badLines.join('\n')}`);
	}
	for (const rel of allSystemFiles.filter((f) => f.endsWith('.vue'))) {
		const lines = fs.readFileSync(path.join(repoRoot, rel), 'utf8').split('\n');
		const badLines = [];
		lines.forEach((line, idx) => {
			if (line.includes('var(--')) return;
			if (bareDarkInkRe.test(line) || bareLightBorderRe.test(line)) badLines.push(`L${idx + 1}: ${line.trim()}`);
		});
		assert.deepEqual(badLines, [], `${rel} has bare dark ink or hardcoded light border that breaks dark mode:\n${badLines.join('\n')}`);
	}

	// 3. Verify EVERY modular pair under web/src/i18n/pages/bubusentry/**/{zh-cn,en}.ts:
	//    100% key-tree parity, 100% {var} interpolation parity, 0 CJK in en.ts (except locale endonym),
	//    0 banned jargon, 0 unused dead keys, and 0 missing references across ALL 44 BubuSentry Vue files.
	function flattenDict(obj, prefix = '', out = {}) {
		for (const [k, v] of Object.entries(obj)) {
			const full = prefix ? `${prefix}.${k}` : k;
			if (v && typeof v === 'object' && !Array.isArray(v)) flattenDict(v, full, out);
			else out[full] = String(v);
		}
		return out;
	}
	function walkAllWebSrc(dir, out = []) {
		for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
			const full = path.join(dir, ent.name);
			if (ent.isDirectory()) walkAllWebSrc(full, out);
			else if (/\.(vue|ts|tsx|js)$/.test(ent.name)) out.push(full);
		}
		return out;
	}
	const combinedSrc = walkAllWebSrc(path.join(repoRoot, 'web/src'))
		.filter((f) => !f.includes(`${path.sep}i18n${path.sep}pages${path.sep}bubusentry${path.sep}`))
		.map((f) => fs.readFileSync(f, 'utf8'))
		.join('\n');

	const { pairs, zh: mergedZh, en: mergedEn } = loadMergedBubuDicts();
	assert.ok(pairs.length >= 32, `Expected >= 32 modular i18n pairs, got ${pairs.length}`);

	for (const p of pairs) {
		const relDir = path.relative(path.join(repoRoot, 'web/src/i18n/pages'), p.dir);
		const flatZh = flattenDict(loadTsDict(p.zh));
		const flatEn = flattenDict(loadTsDict(p.en));
		const zhKeys = Object.keys(flatZh).sort();
		const enKeys = Object.keys(flatEn).sort();
		assert.deepEqual(zhKeys, enKeys, `${relDir}: zh-cn.ts and en.ts key trees must match 100%`);

		for (const k of zhKeys) {
			const pz = [...flatZh[k].matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort().join(',');
			const pe = [...flatEn[k].matchAll(/\{([a-zA-Z0-9_]+)\}/g)].map((m) => m[1]).sort().join(',');
			assert.equal(pz, pe, `${relDir} key "${k}" interpolation mismatch: zh={${pz}} vs en={${pe}}`);
			if (k !== 'bubu.locale.zhCN') {
				assert.equal(/[\u4e00-\u9fff]/.test(flatEn[k]), false, `${relDir} en.ts key "${k}" must not contain CJK: ${flatEn[k]}`);
			}
			assert.equal(bannedJargonRe.test(flatZh[k]), false, `${relDir} zh-cn.ts key "${k}" contains banned jargon: ${flatZh[k]}`);
			bannedJargonRe.lastIndex = 0;
			assert.equal(bannedJargonRe.test(flatEn[k]), false, `${relDir} en.ts key "${k}" contains banned jargon: ${flatEn[k]}`);
			bannedJargonRe.lastIndex = 0;
		}

		// Domain enum & dynamic plugin metadata dictionaries are looked up by runtime code/type;
		// feature modules must have 0 dead keys
		if (!p.dir.endsWith(`${path.sep}domain`) && !p.dir.endsWith(`${path.sep}plugins`)) {
			const dead = zhKeys.filter(
				(k) =>
					!k.startsWith('bubu.aiPanel.status.') &&
					!k.startsWith('bubu.aiops.common.status.') &&
					!combinedSrc.includes(`message.${k}`) &&
					!combinedSrc.includes(k)
			);
			assert.deepEqual(dead, [], `${relDir} has unused dead i18n keys: ${dead.join(', ')}`);
		}
	}

	const flatMergedZh = flattenDict(mergedZh);
	const flatMergedEn = flattenDict(mergedEn);
	for (const rel of allGuardedFiles) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const refs = [...raw.matchAll(/['"]message\.(bubu\.[a-zA-Z0-9_.]+)['"]/g)].map((m) => m[1]);
		const missing = [...new Set(refs)].filter((k) => !(k in flatMergedZh) || !(k in flatMergedEn));
		assert.deepEqual(missing, [], `${rel} references undefined i18n keys: ${missing.join(', ')}`);
	}

	// 4. Runtime check of ALL i18n keys against REAL vue-i18n message compiler (zero @/{}/| compile errors!)
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const VueI18nPkg = webReq('vue-i18n');
	const realI18n = VueI18nPkg.createI18n({
		legacy: false,
		locale: 'zh-cn',
		fallbackLocale: 'zh-cn',
		warnHtmlMessage: false,
		messages: { 'zh-cn': { message: mergedZh }, en: { message: mergedEn } },
	});
	const origConsoleError = console.error;
	const i18nCompileErrors = [];
	for (const [loc, flatDict] of [
		['zh-cn', flatMergedZh],
		['en', flatMergedEn],
	]) {
		realI18n.global.locale.value = loc;
		for (const [key, rawVal] of Object.entries(flatDict)) {
			if (typeof rawVal !== 'string') continue;
			assert.equal(
				rawVal.includes(' | '),
				false,
				`${loc} message.${key} contains unescaped plural separator ' | ': ${rawVal}`
			);
			const captured = [];
			console.error = (...args) => captured.push(args.join(' '));
			try {
				const params = {};
				for (const m of rawVal.matchAll(/\{([a-zA-Z0-9_]+)\}/g)) params[m[1]] = 'X';
				realI18n.global.t(`message.${key}`, params);
			} catch (err) {
				captured.push(String(err));
			} finally {
				console.error = origConsoleError;
			}
			if (captured.length > 0) {
				i18nCompileErrors.push(`${loc} message.${key}: ${captured[0].split('\n')[0]}`);
			}
		}
	}
	assert.deepEqual(i18nCompileErrors, [], `vue-i18n message compilation errors detected:\n${i18nCompileErrors.join('\n')}`);
	realI18n.global.locale.value = 'zh-cn';

	// 5. Runtime check of web/src/utils/bubuDomainI18n.ts with real vue-i18n
	const domainUtilRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/utils/bubuDomainI18n.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+/g, '');
	const domainMod = new Function(
		'i18n',
		transpileTs(
			`${domainUtilRaw}\nreturn { tBubu, alertStatusLabel, handlingStatusLabel, incidentStatusLabel, deliveryStatusLabel, severityLabel, weekdayLabel };`
		)
	)(realI18n);

	assert.equal(domainMod.alertStatusLabel('firing'), '告警中');
	assert.equal(domainMod.incidentStatusLabel('acknowledged'), '处理中');
	assert.equal(domainMod.deliveryStatusLabel('accepted'), '已受理');
	assert.equal(domainMod.severityLabel('P0'), 'P0 致命');
	assert.equal(domainMod.weekdayLabel(1), '周一');

	realI18n.global.locale.value = 'en';
	assert.equal(domainMod.alertStatusLabel('firing'), 'Firing');
	assert.equal(domainMod.incidentStatusLabel('acknowledged'), 'Acknowledged');
	assert.equal(domainMod.deliveryStatusLabel('accepted'), 'Accepted');
	assert.equal(domainMod.severityLabel('P0'), 'P0 Critical');
	assert.equal(domainMod.weekdayLabel(1), 'Mon');
}

// =========================================================================
// Test 13 (Sprint 18.5 · Stage C1/C2): Single Declarative Route Catalog,
// Superuser Guard, Deep-Link Preservation, Fail-Closed Workspace Store,
// Reactive Platform Auth, and Zero Legacy Menu/Button Runtime Dependencies.
// =========================================================================
async function testSprint185StageCDeclarativeRoutingAndReactiveGuards() {
	// 1. Transpile & execute web/src/router/appRouteCatalog.ts directly
	const catalogRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/router/appRouteCatalog.ts'), 'utf8')
		.replace(/\bexport\s+(interface|type)\s+[\s\S]*?\n\}/g, '')
		.replace(/\bexport\s+/g, '');
	const catalogMod = new Function(
		transpileTs(`
			${catalogRaw}
			return {
				APP_ROUTE_CATALOG,
				normalizeRoutePath,
				filterRouteCatalog,
				flattenLeafRoutes,
				isSuperuserOnlyPath,
				findRouteBreadcrumbTrail,
			};
		`)
	)();

	const allLeaves = catalogMod.flattenLeafRoutes(catalogMod.APP_ROUTE_CATALOG);
	const allPaths = allLeaves.map((r) => r.path);

	// Verify exact 7 System Management entries exist and require superuser
	const expectedSystemPaths = ['/user', '/dept', '/role', '/system/identity', '/config', '/loginLog', '/operationLog'];
	for (const p of expectedSystemPaths) {
		assert.equal(allPaths.includes(p), true, `Missing required system route: ${p}`);
		assert.equal(catalogMod.isSuperuserOnlyPath(p), true, `${p} must require platform superuser`);
		assert.equal(catalogMod.isSuperuserOnlyPath(`${p}/?page=2`), true, `${p} with trailing slash & query must require superuser`);
	}
	assert.equal(catalogMod.isSuperuserOnlyPath('/system'), true, '/system catalog must require superuser');

	// Verify retired legacy routes are absent from declarative catalog
	const retiredPaths = ['/menu', '/dictionary', '/file', '/apiWhiteList', '/columns', '/whiteList', '/versionUpgradeLog'];
	for (const rp of retiredPaths) {
		assert.equal(allPaths.includes(rp), false, `Retired legacy route must not be in APP_ROUTE_CATALOG: ${rp}`);
	}

	// Verify every componentPath resolves to a real Vue file on disk
	const missingViews = [];
	for (const leaf of allLeaves) {
		if (!leaf.componentPath) continue;
		const fullVuePath = path.join(repoRoot, 'web/src/views', `${leaf.componentPath}.vue`);
		if (!fs.existsSync(fullVuePath)) {
			missingViews.push(`${leaf.path} -> ${leaf.componentPath}.vue`);
		}
	}
	assert.deepEqual(missingViews, [], `Declarative catalog points to missing view files: ${missingViews.join(', ')}`);

	// Verify /home is affixed workbench, /bubusentry/analytics is visible standalone menu, and /personal is hidden
	const homeRoute = allLeaves.find((r) => r.path === '/home');
	assert.ok(homeRoute && homeRoute.meta.isAffix === true && homeRoute.componentPath === 'bubusentry/home/index', '/home must be affixed workbench');
	const analyticsRoute = allLeaves.find((r) => r.path === '/bubusentry/analytics');
	assert.ok(
		analyticsRoute && analyticsRoute.meta.isHide === false && analyticsRoute.componentPath === 'bubusentry/analytics/index',
		'/bubusentry/analytics must be a visible standalone route'
	);
	const personalRoute = allLeaves.find((r) => r.path === '/personal');
	assert.ok(personalRoute && personalRoute.meta.isHide === true && !personalRoute.meta.requiresSuperuser, '/personal must be hidden from sidebar & open to all authenticated users');

	// Verify filterRouteCatalog for non-superuser (e.g. workspace member with 0 org roles, or auth_no_ws)
	const nonSuperTree = catalogMod.filterRouteCatalog(catalogMod.APP_ROUTE_CATALOG, { isSuperuser: false });
	const nonSuperLeaves = catalogMod.flattenLeafRoutes(nonSuperTree);
	const nonSuperPaths = nonSuperLeaves.map((r) => r.path);
	assert.equal(nonSuperTree.some((n) => n.path === '/system'), false, 'Non-superuser sidebar must not include /system');
	for (const p of expectedSystemPaths) {
		assert.equal(nonSuperPaths.includes(p), false, `Non-superuser routes must exclude ${p}`);
	}
	for (const bizPath of ['/home', '/bubusentry/analytics', '/personal', '/bubusentry/alerts', '/bubusentry/incidents', '/bubusentry/oncall', '/bubusentry/integrations', '/bubusentry/workspaces']) {
		assert.equal(nonSuperPaths.includes(bizPath), true, `Non-superuser must keep business/personal route ${bizPath}`);
		assert.equal(catalogMod.isSuperuserOnlyPath(bizPath), false, `${bizPath} must not require superuser`);
	}

	// Verify filterRouteCatalog for superuser includes /system and all 7 entries
	const superTree = catalogMod.filterRouteCatalog(catalogMod.APP_ROUTE_CATALOG, { isSuperuser: true });
	const superPaths = catalogMod.flattenLeafRoutes(superTree).map((r) => r.path);
	assert.equal(superTree.some((n) => n.path === '/system'), true, 'Superuser sidebar must include /system');
	for (const p of expectedSystemPaths) {
		assert.equal(superPaths.includes(p), true, `Superuser routes must include ${p}`);
	}

	// Verify breadcrumb trail resolves cross-prefix hierarchy (/system -> /user, /bubusentry/ops -> /bubusentry/alerts)
	const userTrail = catalogMod.findRouteBreadcrumbTrail(superTree, '/user').map((n) => n.path);
	assert.deepEqual(userTrail, ['/system', '/user'], 'Breadcrumb trail for /user must include /system parent');
	const alertTrail = catalogMod.findRouteBreadcrumbTrail(nonSuperTree, '/bubusentry/alerts').map((n) => n.path);
	assert.deepEqual(alertTrail, ['/bubusentry/ops', '/bubusentry/alerts'], 'Breadcrumb trail for /bubusentry/alerts must include /bubusentry/ops parent');

	// Verify every declarative catalog node translates cleanly to English via menuI18n.ts (zero CJK fallback)
	const menuRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/utils/menuI18n.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+interface\s+[\s\S]*?\}\s*/gm, '')
		.replace(/\bexport\s+/g, '');
	const mockI18n = {
		global: {
			locale: { value: 'en' },
			t: (k) => (k === 'message.router.home' ? 'Overview' : k === 'message.router.personal' ? 'Profile' : k),
		},
	};
	const menuMod = new Function('i18n', transpileTs(`${menuRaw}\nreturn { resolveMenuTitle };`))(mockI18n);
	const allCatalogNodes = [];
	const collectNodes = (list) => {
		for (const item of list) {
			allCatalogNodes.push(item);
			if (item.children) collectNodes(item.children);
		}
	};
	collectNodes(catalogMod.APP_ROUTE_CATALOG);
	const untranslated = [];
	for (const node of allCatalogNodes) {
		const enTitle = menuMod.resolveMenuTitle(node, undefined, 'en');
		if (/[\u4e00-\u9fff]/.test(enTitle)) {
			untranslated.push(`${node.path} -> ${enTitle}`);
		}
	}
	assert.deepEqual(untranslated, [], `Declarative routes fell back to Chinese in English mode: ${untranslated.join(', ')}`);

	// 2. Execute real buildPostLoginTarget from authHelper.ts for deep-link preservation
	const authHelperRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/views/system/login/authHelper.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+/g, '');
	const authHelperMod = new Function(
		'Cookies',
		'ElMessage',
		'i18n',
		'Session',
		'NextLoading',
		'useUserInfo',
		'initAppRoutes',
		'resetAppSession',
		transpileTs(`${authHelperRaw}\nreturn { buildPostLoginTarget };`)
	)(
		{},
		{},
		mockI18n,
		{},
		{},
		() => ({}),
		async () => true,
		() => {}
	);
	assert.deepEqual(
		authHelperMod.buildPostLoginTarget({
			query: { redirect: '/bubusentry/incidents', params: '{"incident_id":"42","tab":"timeline"}' },
		}),
		{ path: '/bubusentry/incidents', query: { incident_id: '42', tab: 'timeline' } },
		'Deep-link redirect + query params must be preserved across login'
	);
	assert.deepEqual(
		authHelperMod.buildPostLoginTarget({ query: { redirect: '/login', params: '{bad-json' } }, '/home'),
		{ path: '/home' },
		'Redirect to /login must safely fall back to /home'
	);

	// 3. Execute real Pinia useWorkspaceStore + authFunction.ts to verify fail-closed loading, error, account/workspace switch, and superuser reactivity
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const { createPinia, defineStore } = webReq('pinia');
	const testPinia = createPinia();

	const localMap = new Map();
	const mockLocal = {
		get: (k) => (localMap.has(k) ? localMap.get(k) : null),
		set: (k, v) => localMap.set(k, v),
		remove: (k) => localMap.delete(k),
	};
	let mockPermsResponse = { user: null, workspaces: [] };
	let mockPermsShouldThrow = false;
	const mockWorkspaceApi = {
		myPermissions: async () => {
			if (mockPermsShouldThrow) throw new Error('network error');
			return mockPermsResponse;
		},
	};
	const wsStoreRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/stores/workspace.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+/g, '');
	const wsMod = new Function(
		'defineStore',
		'Local',
		'WORKSPACE_STORAGE_KEY',
		'workspaceApi',
		'clearRuleDraftPrefill',
		transpileTs(`${wsStoreRaw}\nreturn { FALLBACK_CAPABILITIES, useWorkspaceStore };`)
	)(defineStore, mockLocal, 'bubusentry_workspace_id', mockWorkspaceApi, () => {});

	// Fail-closed before load (zero unauthorized button flash!)
	assert.equal(wsMod.FALLBACK_CAPABILITIES.can_view, false);
	assert.equal(wsMod.FALLBACK_CAPABILITIES.can_handle, false);
	assert.equal(wsMod.FALLBACK_CAPABILITIES.can_manage_labels, false);
	assert.equal(wsMod.FALLBACK_CAPABILITIES.can_configure, false);
	assert.equal(wsMod.FALLBACK_CAPABILITIES.can_batch_close, false);

	const wsStore = wsMod.useWorkspaceStore(testPinia);
	assert.equal(wsStore.loaded, false);
	assert.equal(wsStore.activeCapabilities.can_handle, false, 'Before fetchPermissions resolves, can_handle must be false');
	assert.equal(wsStore.activeCapabilities.can_configure, false, 'Before fetchPermissions resolves, can_configure must be false');

	// Workspace switch: OWNER (ws 1) -> VIEWER (ws 2)
	mockPermsResponse = {
		user: { id: 10, username: 'alice', name: 'Alice', is_superuser: false },
		workspaces: [
			{
				workspace_id: 1,
				slug: 'ws-a',
				name: 'WS A',
				role_code: 'owner',
				capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'owner', can_view: true, can_handle: true, can_manage_labels: true, can_configure: true, can_batch_close: true },
			},
			{
				workspace_id: 2,
				slug: 'ws-b',
				name: 'WS B',
				role_code: 'viewer',
				capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'viewer', can_view: true, can_handle: false, can_manage_labels: false, can_configure: false, can_batch_close: false },
			},
		],
	};
	await wsStore.fetchPermissions();
	assert.equal(wsStore.loaded, true);
	assert.equal(wsStore.error, false);
	assert.equal(wsStore.activeWorkspaceId, 1);
	assert.equal(wsStore.activeCapabilities.can_configure, true);
	wsStore.setActiveWorkspace(2);
	assert.equal(wsStore.activeCapabilities.can_configure, false, 'Switching to viewer workspace must drop can_configure immediately');
	assert.equal(wsStore.activeCapabilities.can_handle, false, 'Switching to viewer workspace must drop can_handle immediately');

	// R6: Revoking the currently active workspace (ws 2) during refresh MUST NOT silently switch to ws 1!
	mockPermsResponse = {
		user: { id: 10, username: 'alice', name: 'Alice', is_superuser: false },
		workspaces: [
			{
				workspace_id: 1,
				slug: 'ws-a',
				name: 'WS A',
				role_code: 'owner',
				capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'owner', can_view: true, can_handle: true, can_manage_labels: true, can_configure: true, can_batch_close: true },
			},
		],
	};
	await wsStore.fetchPermissions();
	assert.equal(wsStore.activeWorkspaceId, null, 'Revoked active workspace must clear selection instead of silently switching to ws 1');
	assert.equal(wsStore.revokedSelection, true, 'Revoked active workspace must set revokedSelection=true');
	assert.equal(localMap.has('bubusentry_workspace_id'), false, 'Revoked workspace ID must be removed from Local storage');
	assert.equal(wsStore.activeCapabilities.can_configure, false, 'Revoked active workspace must stay fail-closed');

	// Restore selection to ws 1, then verify account switch to zero-workspace user clears activeWorkspaceId
	assert.equal(wsStore.setActiveWorkspace(1), true);
	assert.equal(wsStore.revokedSelection, false);
	assert.equal(wsStore.activeCapabilities.can_configure, true);
	mockPermsResponse = { user: { id: 11, username: 'bob', name: 'Bob', is_superuser: false }, workspaces: [] };
	await wsStore.fetchPermissions();
	assert.equal(wsStore.activeWorkspaceId, null, 'User with 0 workspaces must clear previous activeWorkspaceId');
	assert.equal(localMap.has('bubusentry_workspace_id'), false, 'Stale workspace ID must be removed from Local storage');
	assert.equal(wsStore.activeCapabilities.can_handle, false);

	// R6: Selecting an invalid/unauthorized workspace ID (999) MUST NOT fall back to workspace 1!
	mockPermsResponse = {
		user: { id: 10, username: 'alice', name: 'Alice', is_superuser: false },
		workspaces: [
			{
				workspace_id: 1,
				slug: 'ws-a',
				name: 'WS A',
				role_code: 'owner',
				capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'owner', can_view: true, can_handle: true, can_manage_labels: true, can_configure: true, can_batch_close: true },
			},
		],
	};
	await wsStore.fetchPermissions();
	assert.equal(wsStore.activeWorkspaceId, 1);
	assert.equal(wsStore.setActiveWorkspace(999), false, 'setActiveWorkspace(999) must reject unknown workspace');
	assert.equal(wsStore.activeWorkspaceId, null);
	assert.equal(wsStore.activeWorkspace, null);
	assert.equal(wsStore.activeCapabilities.can_configure, false, 'Invalid workspace must stay fail-closed (no fallback to ws 1)');
	wsStore.activeWorkspaceId = 999; // even direct state tamper must never fall back to workspaces[0]
	assert.equal(wsStore.activeWorkspace, null);
	assert.equal(wsStore.activeCapabilities.can_configure, false);

	// R6: Superuser loads successfully, then subsequent refresh fails -> error=true AND isPlatformSuperuser MUST drop to false
	wsStore.reset();
	mockPermsResponse = {
		user: { id: 1, username: 'admin', name: 'Admin', is_superuser: true },
		workspaces: [
			{
				workspace_id: 1,
				slug: 'ws-a',
				name: 'WS A',
				role_code: 'owner',
				capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'owner', can_view: true, can_handle: true, can_manage_labels: true, can_configure: true, can_batch_close: true },
			},
		],
	};
	await wsStore.fetchPermissions();
	assert.equal(wsStore.isPlatformSuperuser, true);
	assert.equal(wsStore.activeCapabilities.can_configure, true);

	mockPermsShouldThrow = true;
	await wsStore.fetchPermissions();
	assert.equal(wsStore.error, true);
	assert.equal(wsStore.loaded, true);
	assert.equal(wsStore.currentUser, null, 'Failed refresh must clear stale currentUser');
	assert.equal(wsStore.isPlatformSuperuser, false, 'Failed refresh must revoke isPlatformSuperuser immediately');
	assert.equal(wsStore.activeCapabilities.can_configure, false);
	assert.equal(wsStore.activeCapabilities.can_handle, false);

	// R6: Out-of-order response across account switch must NOT let slow superuser overwrite fast viewer
	mockPermsShouldThrow = false;
	let resolveSlowSuperuser;
	let callCount = 0;
	mockWorkspaceApi.myPermissions = () => {
		callCount += 1;
		if (callCount === 1) {
			return new Promise((resolve) => {
				resolveSlowSuperuser = resolve;
			});
		}
		return Promise.resolve({
			user: { id: 22, username: 'viewer2', name: 'Viewer2', is_superuser: false },
			workspaces: [
				{
					workspace_id: 2,
					slug: 'ws-b',
					name: 'WS B',
					role_code: 'viewer',
					capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'viewer', can_view: true },
				},
			],
		});
	};
	const slowP = wsStore.fetchPermissions();
	wsStore.reset();
	await wsStore.fetchPermissions();
	resolveSlowSuperuser({
		user: { id: 1, username: 'admin', name: 'Admin', is_superuser: true },
		workspaces: [{ workspace_id: 1, slug: 'ws-a', name: 'WS A', role_code: 'owner', capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'owner', can_configure: true } }],
	});
	await slowP;
	assert.equal(wsStore.currentUser?.username, 'viewer2', 'Stale out-of-order response must be discarded');
	assert.equal(wsStore.isPlatformSuperuser, false);
	assert.equal(wsStore.activeWorkspaceId, 2);

	// R6: Full-page reload (brand-new Pinia instance, loaded=false) with persisted revoked workspace ID (2)
	// MUST treat it as revocation rather than silently activating workspace 1!
	localMap.set('bubusentry_workspace_id', 2);
	mockPermsShouldThrow = false;
	mockWorkspaceApi.myPermissions = async () => ({
		user: { id: 10, username: 'alice', name: 'Alice', is_superuser: false },
		workspaces: [
			{
				workspace_id: 1,
				slug: 'ws-a',
				name: 'WS A',
				role_code: 'owner',
				capabilities: { ...wsMod.FALLBACK_CAPABILITIES, role_code: 'owner', can_view: true, can_handle: true, can_manage_labels: true, can_configure: true, can_batch_close: true },
			},
		],
	});
	const reloadedStore = wsMod.useWorkspaceStore(createPinia());
	assert.equal(reloadedStore.loaded, false);
	assert.equal(reloadedStore.activeWorkspaceId, 2);
	await reloadedStore.fetchPermissions();
	assert.equal(reloadedStore.activeWorkspaceId, null, 'Full-page reload with revoked persisted workspace ID must clear selection');
	assert.equal(reloadedStore.revokedSelection, true, 'Full-page reload with revoked persisted workspace ID must flag revokedSelection');
	assert.equal(localMap.has('bubusentry_workspace_id'), false, 'Revoked persisted workspace ID must be cleared from Local storage');
	assert.equal(reloadedStore.activeCapabilities.can_configure, false);

	// R6 & Decision #1: Single frontend platform superuser source across router, appRoutes, workspaces, and hub
	const routerSrc = fs.readFileSync(path.join(repoRoot, 'web/src/router/index.ts'), 'utf8');
	assert.equal(routerSrc.includes('workspaceStore.isPlatformSuperuser'), true, 'router/index.ts must guard superuser routes via workspaceStore.isPlatformSuperuser');
	assert.equal(routerSrc.includes('userInfos.is_superuser'), false, 'router/index.ts must not read secondary userInfos.is_superuser');
	const appRoutesSrc = fs.readFileSync(path.join(repoRoot, 'web/src/router/appRoutes.ts'), 'utf8');
	assert.equal(appRoutesSrc.includes('workspaceStore.isPlatformSuperuser'), true, 'router/appRoutes.ts must derive isSuperuser from workspaceStore.isPlatformSuperuser');
	const wsPageSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/workspaces/index.vue'), 'utf8');
	assert.equal(wsPageSrc.includes('workspaceStore.isPlatformSuperuser'), true, 'workspaces/index.vue must use fail-closed workspaceStore.isPlatformSuperuser');
	assert.equal(wsPageSrc.includes('workspaceStore.revokedSelection'), true, 'workspaces/index.vue must keep selection empty when revokedSelection is true');
	const hubPageSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/hub/index.vue'), 'utf8');
	assert.equal(hubPageSrc.includes('workspaceStore.isPlatformSuperuser'), true, 'hub/index.vue must use fail-closed workspaceStore.isPlatformSuperuser');
	assert.equal(hubPageSrc.includes("r?.key === 'admin'"), false, 'hub/index.vue must not grant platform identity access to org admin role');

	// R7: operationLog/index.vue must load full scrubbed detail via api.GetObj on demand
	const opLogVueSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/log/operationLog/index.vue'), 'utf8');
	assert.equal(opLogVueSrc.includes('api.GetObj('), true, 'operationLog/index.vue must fetch detail payloads via api.GetObj on demand');

	// Runtime chain must NOT invoke retired menu/button endpoints or isRequestRoutes branching
	const runtimeFiles = [
		'web/src/router/index.ts',
		'web/src/router/appRoutes.ts',
		'web/src/router/frontEnd.ts',
		'web/src/router/backEnd.ts',
		'web/src/views/system/login/authHelper.ts',
		'web/src/views/system/login/component/account.vue',
		'web/src/views/system/login/component/changePwd.vue',
	];
	for (const rel of runtimeFiles) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const stripped = raw.replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
		assert.equal(stripped.includes('menu/web_router'), false, `${rel} must not call retired menu/web_router`);
		assert.equal(stripped.includes('menu_button_all_permission'), false, `${rel} must not call retired menu_button_all_permission`);
		assert.equal(stripped.includes('BtnPermissionStore'), false, `${rel} must not reference BtnPermissionStore`);
		assert.equal(stripped.includes('useFrontendMenuStore'), false, `${rel} must not reference useFrontendMenuStore`);
		assert.equal(stripped.includes('isRequestRoutes'), false, `${rel} must not branch on isRequestRoutes`);
	}
}

// =========================================================================
// Test 14 (Sprint 18.5 · Stage D1–D4): Native Element Plus Rewrite of All 6
// System Management Pages (Zero FastCrud, Double-Click Edit, Read-Only Logs,
// Bilingual Enum Contract, Zero Gender Pie Chart).
// =========================================================================
async function testSprint185StageDNativeSystemPages() {
	const stageDFiles = [
		'web/src/views/system/user/index.vue',
		'web/src/views/system/user/UserFormDialog.vue',
		'web/src/views/system/user/UserResetPasswordDialog.vue',
		'web/src/views/system/user/UserImportDialog.vue',
		'web/src/views/system/user/UserImBindingsDialog.vue',
		'web/src/views/system/user/api.ts',
		'web/src/views/system/dept/index.vue',
		'web/src/views/system/dept/api.ts',
		'web/src/views/system/role/index.vue',
		'web/src/views/system/role/RoleFormDialog.vue',
		'web/src/views/system/role/RoleMembersDrawer.vue',
		'web/src/views/system/role/api.ts',
		'web/src/views/system/config/index.vue',
		'web/src/views/system/config/api.ts',
		'web/src/views/system/config/components/formContent.vue',
		'web/src/views/system/config/components/addTabs.vue',
		'web/src/views/system/config/components/addContent.vue',
		'web/src/views/system/config/components/components/crudTable.vue',
		'web/src/views/system/log/loginLog/index.vue',
		'web/src/views/system/log/loginLog/api.ts',
		'web/src/views/system/log/operationLog/index.vue',
		'web/src/views/system/log/operationLog/api.ts',
	];

	for (const rel of stageDFiles) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		assert.equal(raw.includes('@fast-crud/'), false, `${rel} must have zero @fast-crud imports`);
		assert.equal(raw.includes('<fs-crud'), false, `${rel} must not render <fs-crud>`);
		assert.equal(raw.includes('<fs-page'), false, `${rel} must not render <fs-page>`);
		assert.equal(/\bisEn\s*\?/.test(raw), false, `${rel} must not use isEn ? ternaries`);
	}

	// D1: User page double-click edit, PaginationBar, TableSearchInput, controlled reset & IM override
	const userVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/index.vue'), 'utf8');
	const userResetPwdDialogVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/UserResetPasswordDialog.vue'), 'utf8');
	assert.equal(userVue.includes('@row-dblclick="openEditUser"'), true, 'User table must support double-click edit');
	assert.equal(userVue.includes('<PaginationBar'), true, 'User page must reuse PaginationBar');
	assert.equal(userVue.includes('<TableSearchInput'), true, 'User page must reuse TableSearchInput');
	assert.equal(userVue.includes('resetToDefaultPassword'), true, 'User page must support controlled default password reset');
	assert.equal(userResetPwdDialogVue.includes('resetCustomPassword'), true, 'UserResetPasswordDialog must support explicit custom password reset');

	// D2: Dept page has NO gender pie chart / echarts, supports double-click edit on tree node + member row
	const deptVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/dept/index.vue'), 'utf8');
	assert.equal(deptVue.includes('echarts'), false, 'Dept page must not render gender pie chart');
	assert.equal(deptVue.includes('@dblclick.stop="openEditDept(data)"'), true, 'Dept tree node must support double-click edit');
	assert.equal(deptVue.includes('@row-dblclick="openEditMember"'), true, 'Dept member row must support double-click edit');
	assert.equal(deptVue.includes('<UserFormDialog'), true, 'Dept page must reuse shared UserFormDialog');

	// D2: Role page has double-click edit + Members drawer, zero legacy Menu/Button/Field permission tabs
	const roleVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/role/index.vue'), 'utf8');
	assert.equal(roleVue.includes('@row-dblclick="openEditRole"'), true, 'Role table must support double-click edit');
	assert.equal(roleVue.includes('RoleMenuTree'), false, 'Role page must not include retired Menu permission tree');
	assert.equal(roleVue.includes('RoleMenuBtn'), false, 'Role page must not include retired MenuButton permissions');
	assert.equal(roleVue.includes('RoleMenuField'), false, 'Role page must not include retired MenuField permissions');

	// D3: Config page keeps secret masking, blank-preserve, clear_value, double-click row edit, and native array editor
	const cfgFormVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/config/components/formContent.vue'), 'utf8');
	assert.equal(cfgFormVue.includes('@dblclick="onEdit(index)"'), true, 'Config item row must support double-click metadata edit');
	assert.equal(cfgFormVue.includes('getStaticConfigSettingOptions'), true, 'Config form must resolve built-in options without Dictionary CRUD');
	const cfgArrayVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/config/components/components/crudTable.vue'), 'utf8');
	assert.equal(cfgArrayVue.includes('hasDuplicateKeys'), true, 'Native array editor must detect duplicate keys');

	// D4: Login & Operation logs are strictly read-only with FocusDetailDrawer
	for (const logName of ['loginLog', 'operationLog']) {
		const logApi = fs.readFileSync(path.join(repoRoot, `web/src/views/system/log/${logName}/api.ts`), 'utf8');
		assert.equal(logApi.includes('AddObj'), false, `${logName}/api.ts must not expose AddObj`);
		assert.equal(logApi.includes('UpdateObj'), false, `${logName}/api.ts must not expose UpdateObj`);
		assert.equal(logApi.includes('DelObj'), false, `${logName}/api.ts must not expose DelObj`);
		const logVue = fs.readFileSync(path.join(repoRoot, `web/src/views/system/log/${logName}/index.vue`), 'utf8');
		assert.equal(logVue.includes('<FocusDetailDrawer'), true, `${logName}/index.vue must reuse FocusDetailDrawer`);
		assert.equal(logVue.includes('<PaginationBar'), true, `${logName}/index.vue must reuse PaginationBar`);
		assert.equal(logVue.includes('<TableSearchInput'), true, `${logName}/index.vue must reuse TableSearchInput`);
	}

	// Execute real systemEnums.ts against real vue-i18n in both zh-cn & en
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const VueI18nPkg = webReq('vue-i18n');
	const loadTsDict = (relPath) => {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8').replace(/export\s+default\s+/, 'return ');
		return new Function(transpileTs(raw))();
	};
	const zhRoot = loadTsDict('web/src/i18n/pages/bubusentry/zh-cn.ts');
	const enRoot = loadTsDict('web/src/i18n/pages/bubusentry/en.ts');
	const zhDomain = loadTsDict('web/src/i18n/pages/bubusentry/domain/zh-cn.ts');
	const enDomain = loadTsDict('web/src/i18n/pages/bubusentry/domain/en.ts');
	const realI18n = VueI18nPkg.createI18n({
		legacy: false,
		locale: 'zh-cn',
		fallbackLocale: 'zh-cn',
		warnHtmlMessage: false,
		messages: {
			'zh-cn': { message: { bubu: { ...zhRoot.bubu, ...zhDomain.bubu } } },
			en: { message: { bubu: { ...enRoot.bubu, ...enDomain.bubu } } },
		},
	});
	const enumRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/utils/systemEnums.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+interface\s+[\s\S]*?\n\}/g, '')
		.replace(/\bexport\s+/g, '');
	const enumMod = new Function(
		'i18n',
		transpileTs(`
			${enumRaw}
			return {
				getGenderOptions,
				getGenderLabel,
				getUserTypeOptions,
				getUserTypeLabel,
				getActiveStatusOptions,
				getYesNoOptions,
				getLoginTypeOptions,
				getLoginTypeLabel,
				getConfigFormTypeOptions,
				getStaticConfigSettingOptions,
			};
		`)
	)(realI18n);

	// Chinese labels
	assert.equal(enumMod.getGenderLabel(0), '未知');
	assert.equal(enumMod.getGenderLabel(1), '男');
	assert.equal(enumMod.getGenderLabel(2), '女');
	assert.equal(enumMod.getUserTypeLabel(0), '后台用户');
	assert.equal(enumMod.getLoginTypeLabel(1), '普通登录');
	assert.deepEqual(enumMod.getStaticConfigSettingOptions('gender').map((o) => o.value), ['0', '1', '2']);
	const initCfgJson = JSON.parse(fs.readFileSync(path.join(repoRoot, 'backend/core/system/fixtures/init_systemconfig.json'), 'utf8'));
	assert.deepEqual(initCfgJson.map((g) => g.key), ['base', 'login'], 'init_systemconfig.json must only seed active base and login groups');

	// Instant English switch
	realI18n.global.locale.value = 'en';
	assert.equal(enumMod.getGenderLabel(0), 'Unknown');
	assert.equal(enumMod.getGenderLabel(1), 'Male');
	assert.equal(enumMod.getGenderLabel(2), 'Female');
	assert.equal(enumMod.getUserTypeLabel(0), 'Console User');
	assert.equal(enumMod.getUserTypeLabel(1), 'Portal User');
	assert.equal(enumMod.getLoginTypeLabel(1), 'Standard Login');
	assert.equal(enumMod.getLoginTypeLabel(2), 'WeChat QR Login');
	assert.equal(enumMod.getConfigFormTypeOptions().length, 14);

	// 4. Cross-page consistency guard across all 6 rewritten System Admin pages
	const deptPageSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/dept/index.vue'), 'utf8');
	const userPageSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/index.vue'), 'utf8');
	const rolePageSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/role/index.vue'), 'utf8');
	const configPageSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/config/index.vue'), 'utf8');
	const formContentSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/config/components/formContent.vue'), 'utf8');

	// Disabled departments must NOT use strikethrough (looks like deleted)
	assert.equal(deptPageSrc.includes('line-through'), false, 'dept/index.vue must not use line-through on disabled departments');
	assert.equal(userPageSrc.includes('line-through'), false, 'user/index.vue must not use line-through on disabled departments');
	// KeepAlive drawer auto-close across raw el-drawer system pages
	assert.equal(deptPageSrc.includes('onDeactivated'), true, 'dept/index.vue must close drawer on KeepAlive deactivation');
	assert.equal(rolePageSrc.includes('onDeactivated'), true, 'role/index.vue must close drawer on KeepAlive deactivation');
	assert.equal(configPageSrc.includes('onDeactivated'), true, 'config/index.vue must close drawers on KeepAlive deactivation');
	// User page keeps Delete visible alongside Edit/Reset Password and shows dblclick hint
	assert.equal(userPageSrc.includes('dblclickRowHint'), true, 'user/index.vue must display double-click edit hint');
	assert.equal(userPageSrc.includes('command="delete"'), false, 'user/index.vue must not hide Delete inside resetPassword dropdown');
	// Role page provides Reset button alongside Refresh
	assert.equal(rolePageSrc.includes('handleResetFilters'), true, 'role/index.vue must provide Reset filter button');
	// Config page uses unified text link buttons (no icon-only Edit/Delete)
	assert.equal(formContentSrc.includes(':icon="Edit"'), false, 'config formContent must use unified link text buttons');
	assert.equal(formContentSrc.includes(':icon="Delete"'), false, 'config formContent must use unified link text buttons');
}

// =========================================================================
// Test 15 (Sprint 18.5 · Stage E1/E2): Complete FastCrud Elimination,
// Retired Scaffolding Removal, Bubu Default Avatar & Scoped Uploads.
// =========================================================================
async function testSprint185StageEZeroFastCrudAndBubuAvatar() {
	// 1. Zero @fast-crud/* in package.json, optional local package-lock.json / node_modules (R8: clean checkout safe), and all web/src files
	const pkgJson = fs.readFileSync(path.join(repoRoot, 'web/package.json'), 'utf8');
	assert.equal(pkgJson.includes('@fast-crud/'), false, 'web/package.json must have 0 @fast-crud dependencies');
	const pkgLockPath = path.join(repoRoot, 'web/package-lock.json');
	if (fs.existsSync(pkgLockPath)) {
		const pkgLock = fs.readFileSync(pkgLockPath, 'utf8');
		assert.equal(pkgLock.includes('@fast-crud/'), false, 'web/package-lock.json must have 0 @fast-crud entries when present');
	}
	const fastCrudNodeModulesDir = path.join(repoRoot, 'web/node_modules/@fast-crud');
	assert.equal(fs.existsSync(fastCrudNodeModulesDir), false, 'web/node_modules/@fast-crud must not exist');

	const walkAllSrc = (dir) => {
		const out = [];
		for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
			const full = path.join(dir, ent.name);
			if (ent.isDirectory()) out.push(...walkAllSrc(full));
			else if (/\.(vue|ts|tsx|js|scss|css)$/.test(ent.name)) out.push(full);
		}
		return out;
	};
	for (const full of walkAllSrc(path.join(repoRoot, 'web/src'))) {
		const raw = fs.readFileSync(full, 'utf8');
		assert.equal(raw.includes('@fast-crud/'), false, `${path.relative(repoRoot, full)} must not reference @fast-crud/`);
	}

	// 2. Retired directories and files must not exist
	for (const retiredRel of [
		'web/src/settings.ts',
		'web/src/plugin/permission',
		'web/src/stores/btnPermission.ts',
		'web/src/stores/dictionary.ts',
		'web/src/stores/frontendMenu.ts',
		'web/src/directive/authDirective.ts',
		'web/src/utils/authFunction.ts',
		'web/src/utils/dictionary.ts',
		'web/src/utils/commonCrud.ts',
		'web/src/views/system/menu',
		'web/src/views/system/dictionary',
		'web/src/views/system/fileList',
		'web/src/views/system/whiteList',
		'web/src/views/system/columns',
		'web/src/components/avatarSelector',
		'web/src/components/fileSelector',
		'web/src/components/dvaSelect',
		'web/src/components/calendar',
	]) {
		assert.equal(fs.existsSync(path.join(repoRoot, retiredRel)), false, `Retired path must be removed: ${retiredRel}`);
	}

	// 3. Bubu default avatar & scoped self-avatar upload + direct Excel import (zero /api/system/file/)
	for (const rel of [
		'web/src/stores/userInfo.ts',
		'web/src/layout/navBars/breadcrumb/user.vue',
		'web/src/views/system/personal/index.vue',
	]) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		assert.equal(raw.includes('logo-mark-circle.png'), true, `${rel} must use Bubu logo-mark-circle.png as default avatar`);
	}
	const personalApi = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/personal/api.ts'), 'utf8');
	assert.equal(personalApi.includes('/api/system/user/upload_avatar/'), true, 'personal/api.ts must use scoped upload_avatar endpoint');
	assert.equal(personalApi.includes('api/system/file/'), false, 'personal/api.ts must not use retired api/system/file/');
	const userVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/index.vue'), 'utf8');
	const userImportDialogVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/system/user/UserImportDialog.vue'), 'utf8');
	assert.equal(userImportDialogVue.includes('api/system/user/import_data/'), true, 'UserImportDialog.vue must upload Excel directly to import_data');
	assert.equal(userVue.includes('api/system/file/'), false, 'user/index.vue must not use retired api/system/file/');
	assert.equal(userImportDialogVue.includes('api/system/file/'), false, 'UserImportDialog.vue must not use retired api/system/file/');
}

async function testFocusDrawerKeepAliveMultiLabelAndDeepLink() {
	// 1. FocusDetailDrawer must auto-close on KeepAlive deactivation (eliminates cross-page ghost drawers)
	const drawerRaw = fs.readFileSync(
		path.join(repoRoot, 'web/src/components/bubusentry/FocusDetailDrawer.vue'),
		'utf8'
	);
	assert.equal(drawerRaw.includes('onDeactivated'), true, 'FocusDetailDrawer.vue must import and register onDeactivated');
	const drawerScript = extractScriptSetup('web/src/components/bubusentry/FocusDetailDrawer.vue');
	const deactivatedMatch = drawerScript.match(/onDeactivated\(\(\)\s*=>\s*\{[\s\S]*?\}\);/);
	assert.ok(deactivatedMatch, 'FocusDetailDrawer.vue must contain onDeactivated callback');
	let deactivatedCb = null;
	const emitted = [];
	const propsState = { modelValue: true };
	const runDeactivatedHook = new Function(
		'onDeactivated',
		'props',
		'emit',
		transpileTs(deactivatedMatch[0])
	);
	runDeactivatedHook(
		(cb) => {
			deactivatedCb = cb;
		},
		propsState,
		(evt, val) => emitted.push([evt, val])
	);
	assert.equal(typeof deactivatedCb, 'function');
	deactivatedCb();
	assert.deepEqual(emitted, [['update:modelValue', false]], 'Deactivating an open FocusDetailDrawer must emit update:modelValue=false');
	propsState.modelValue = false;
	deactivatedCb();
	assert.equal(emitted.length, 1, 'Deactivating an already closed FocusDetailDrawer must be a no-op');

	// 2. Alerts console: multi-select labels stay open in drawer, track selected state, clear & view results, and close drawer before jumpToIncident
	const alertsBodyRaw = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertDetailBody.vue'),
		'utf8'
	);
	const alertsStreamRaw = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertStreamPane.vue'),
		'utf8'
	);
	const alertsScript = extractScriptSetup('web/src/views/bubusentry/alerts/index.vue');
	assert.equal(
		alertsBodyRaw.includes('class="drawer-filter-bar"'),
		true,
		'AlertDetailBody.vue must render inline drawer filter bar'
	);
	assert.equal(
		alertsBodyRaw.includes('class="label-chip-check"'),
		true,
		'AlertDetailBody.vue must render selected checkmark on label chips'
	);
	assert.equal(
		alertsStreamRaw.includes(':data-alert-id="row.id"'),
		true,
		'AlertStreamPane.vue must bind data-alert-id on alert rows'
	);

	const selectedLabels = ref([]);
	const detailDrawerVisible = ref(true);
	let fetchCalls = 0;
	const pushedRoutes = [];
	const alertsFns = new Function(
		'selectedLabels',
		'detailDrawerVisible',
		'fetchAlerts',
		'router',
		transpileTs(`
			${extractFunctionSource(alertsScript, 'isLabelSelected')}
			${extractFunctionSource(alertsScript, 'toggleLabelFilter')}
			${extractFunctionSource(alertsScript, 'clearSelectedLabels')}
			${extractFunctionSource(alertsScript, 'closeDrawerToFilteredList')}
			${extractFunctionSource(alertsScript, 'jumpToIncident')}
			return { isLabelSelected, toggleLabelFilter, clearSelectedLabels, closeDrawerToFilteredList, jumpToIncident };
		`)
	)(
		selectedLabels,
		detailDrawerVisible,
		() => {
			fetchCalls += 1;
		},
		{
			push: (r) => pushedRoutes.push(r),
		}
	);
	alertsFns.toggleLabelFilter('env:prod');
	alertsFns.toggleLabelFilter('service:payment');
	assert.equal(detailDrawerVisible.value, true, 'Multi-selecting labels inside drawer must NOT force-close the drawer');
	assert.equal(alertsFns.isLabelSelected('env', 'prod'), true);
	assert.equal(alertsFns.isLabelSelected('service', 'payment'), true);
	assert.equal(fetchCalls, 2);
	alertsFns.toggleLabelFilter('env:prod');
	assert.equal(alertsFns.isLabelSelected('env', 'prod'), false, 'Clicking an active label must toggle it off');
	alertsFns.closeDrawerToFilteredList();
	assert.equal(detailDrawerVisible.value, false, 'Clicking View Results must close the drawer');
	detailDrawerVisible.value = true;
	alertsFns.clearSelectedLabels();
	assert.deepEqual(selectedLabels.value, []);
	alertsFns.jumpToIncident(42);
	assert.equal(detailDrawerVisible.value, false, 'jumpToIncident must close alert drawer before navigating');
	assert.deepEqual(pushedRoutes[0], { path: '/bubusentry/incidents', query: { incident_id: '42' } });

	// 3. Incidents console: deep-link prepends off-page incident, scrolls into view, preserves active card highlight on close, and cleans incident_id from URL
	const incListRaw = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/incidents/IncidentListPane.vue'),
		'utf8'
	);
	const incScript = extractScriptSetup('web/src/views/bubusentry/incidents/index.vue');
	assert.equal(
		incListRaw.includes(':data-incident-id="inc.id"'),
		true,
		'IncidentListPane.vue must bind data-incident-id on incident cards'
	);
	assert.equal(
		incListRaw.includes('active: activeIncident?.id === inc.id,'),
		true,
		'IncidentListPane.vue must keep active highlight on activeIncident after closing drawer'
	);
	assert.equal(
		incListRaw.includes('active: detailDrawerVisible && activeIncident?.id === inc.id'),
		false,
		'IncidentListPane.vue must not drop card highlight when drawer closes'
	);

	const incRoute = { query: { incident_id: '999', scope: 'all' } };
	const incFilters = { scope: 'mine', status: 'triggered,acknowledged' };
	const incidents = ref([{ id: 1, incident_no: 'INC-1' }]);
	const activeIncident = ref(null);
	const incDrawerVisible = ref(false);
	const scrolledIds = [];
	const loadedIds = [];
	const replacedRoutes = [];
	const incFns = new Function(
		'route',
		'filters',
		'Local',
		'INCIDENT_SCOPE_STORAGE_KEY',
		'fetchIncidents',
		'incidents',
		'activeIncident',
		'detailDrawerVisible',
		'incidentApi',
		'scrollIncidentIntoView',
		'loadDetail',
		'router',
		transpileTs(`
			${extractFunctionSource(incScript, 'selectIncidentFromQuery')}
			${extractFunctionSource(incScript, 'handleIncidentDrawerClosed')}
			return { selectIncidentFromQuery, handleIncidentDrawerClosed };
		`)
	)(
		incRoute,
		incFilters,
		{ set: () => {} },
		'bubusentry_incident_scope',
		async () => {},
		incidents,
		activeIncident,
		incDrawerVisible,
		{ get: async (id) => ({ id, incident_no: `INC-${id}` }) },
		async (id) => {
			scrolledIds.push(id);
		},
		async (id) => {
			loadedIds.push(id);
		},
		{
			replace: (r) => replacedRoutes.push(r),
		}
	);
	await incFns.selectIncidentFromQuery();
	assert.equal(incDrawerVisible.value, true, 'Deep-link must open incident drawer');
	assert.equal(activeIncident.value?.id, 999);
	assert.equal(incidents.value[0]?.id, 999, 'Off-page deep-linked incident must be prepended into list so closing drawer locates it');
	assert.deepEqual(scrolledIds, [999], 'Deep-link must scroll target incident card into view');
	assert.deepEqual(loadedIds, [999]);
	incDrawerVisible.value = false;
	incFns.handleIncidentDrawerClosed();
	assert.deepEqual(replacedRoutes[0], { path: '/bubusentry/incidents', query: { scope: 'all' } }, 'Closing incident drawer must strip incident_id while preserving other query params');
	assert.deepEqual(scrolledIds, [999, 999], 'Closing incident drawer must ensure active incident card stays in view');
}

async function testSprint187WorkspaceScopeAndOnCallCalendarRegressions() {
	const { createRequire } = await import('node:module');
	const requireWeb = createRequire(new URL('../web/package.json', import.meta.url));
	const vue = requireWeb('vue');
	const { parse, compileScript, compileTemplate } = requireWeb('vue/compiler-sfc');
	const ts = requireWeb('typescript');
	const tick = () => new Promise((resolve) => setImmediate(resolve));
	const empty = async () => ({ results: [] });

	const renderer = vue.createRenderer({
		createElement: (tag) => ({ tag, children: [] }),
		createText: (text) => ({ text }),
		createComment: () => ({}),
		insert(el, parent, anchor) {
			el.parent = parent;
			const i = parent.children.indexOf(anchor);
			parent.children.splice(i < 0 ? parent.children.length : i, 0, el);
		},
		remove(el) {
			if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1);
		},
		parentNode: (el) => el.parent,
		nextSibling: (el) => el.parent?.children[el.parent.children.indexOf(el) + 1],
		setText(el, text) {
			el.text = text;
		},
		setElementText(el, text) {
			el.text = text;
		},
		patchProp() {},
	});

	function mountSfcDir(dir, files, api, { confirmFn } = {}) {
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			revokedSelection: false,
			isPlatformSuperuser: false,
			activeCapabilities: { can_configure: true, can_handle: true },
			setActiveWorkspace(id) {
				this.activeWorkspaceId = id;
			},
			fetchPermissions: async () => {},
		});
		const mocks = {
			vue,
			'vue-router': { useRouter: () => ({ push() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (key) => key }) },
			'element-plus': {
				ElMessage: { success() {}, warning() {} },
				ElMessageBox: { confirm: confirmFn || (async () => true) },
			},
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (value) => vue.ref(value) },
			'/@/utils/bubuDomainI18n': { weekdayLabel: String, severityLabel: String },
			'/@/utils/appearance': { resolvedIsDark: vue.ref(false) },
			'/@/api/bubusentry/workspace': api,
			'/@/api/bubusentry/oncall': api,
		};
		const stub = { render() { return null; } };
		function load(name) {
			const filename = `${name}.vue`;
			const source = fs.readFileSync(
				path.join(repoRoot, 'web/src/views/bubusentry', dir, filename),
				'utf8'
			);
			const { descriptor } = parse(source, { filename });
			const script = compileScript(descriptor, { id: `s187_${dir}_${name}` });
			const tpl = compileTemplate({
				source: descriptor.template.content,
				filename,
				id: `s187_${dir}_${name}`,
				compilerOptions: { bindingMetadata: script.bindings },
			});
			assert.deepEqual(tpl.errors, [], `${dir}/${filename} template must compile cleanly`);
			function evaluate(code) {
				const out = {};
				const js = ts.transpile(code, {
					target: ts.ScriptTarget.ES2021,
					module: ts.ModuleKind.CommonJS,
					esModuleInterop: true,
				});
				new Function('exports', 'require', js)(out, (id) => {
					if (id in mocks) return mocks[id];
					if (id.endsWith('.vue')) return stub;
					throw new Error(`Unexpected module import in S187 SFC test: ${id}`);
				});
				return out;
			}
			return { ...evaluate(script.content).default, render: evaluate(tpl.code).render };
		}
		for (const f of files) mocks[`./${f}.vue`] = load(f);
		const app = renderer.createApp(load('index'));
		app.directive('loading', {});
		app.component('el-table', stub);
		app.config.warnHandler = () => {};
		const root = app.mount({ children: [] });
		return { store, state: root.$.setupState, app };
	}

	// 1) S187-R2: OnCall calendar loads on first render, workspace switch, rapid switch, and clears when empty
	{
		const calCalls = [];
		const ovCalls = [];
		let schedList = [{ id: 11, name: 'Primary', layers: [] }];
		const { store, app, state } = mountSfcDir('oncall', ['OnCallCalendarCard', 'OnCallSchedulesTab'], {
			oncallApi: {
				listSchedules: async () => ({ results: schedList }),
				listPolicies: empty,
				listOverrides: async (id) => {
					ovCalls.push(id);
					return empty();
				},
				calendar: async (id) => {
					calCalls.push(id);
					return { days: [{ date: '2026-12-26', weekday: 'Sat' }] };
				},
			},
			workspaceApi: { listTeams: empty, listMembers: empty, orgDirectory: empty },
			notificationApi: { listChannels: empty },
		});
		await tick();
		assert.equal(state.selectedSchedule?.id, 11);
		schedList = [{ id: 22, name: 'Secondary', layers: [] }];
		store.activeWorkspaceId = 2;
		await tick();
		assert.equal(state.selectedSchedule?.id, 22);
		assert.deepEqual(ovCalls, [11, 22], 'OnCall overrides must load once per selected schedule');
		assert.deepEqual(calCalls, [11, 22], 'OnCall calendar must load on initial render and workspace switch');
		// Switching to an empty workspace clears selectedSchedule and overrides
		schedList = [];
		store.activeWorkspaceId = 3;
		await tick();
		assert.equal(state.selectedSchedule, null, 'Empty workspace must clear selectedSchedule');
		app.unmount();
	}

	// 1b) S187-R2: Pending schedule switch clears overrides & calendar; failed load stays empty; rapid switch drops late response
	{
		let doneCal22;
		let doneOv22;
		let fail33 = false;
		const { app, state } = mountSfcDir('oncall', ['OnCallCalendarCard', 'OnCallSchedulesTab'], {
			oncallApi: {
				listSchedules: async () => ({
					results: [11, 22, 33].map((id) => ({ id, name: String(id), layers: [] })),
				}),
				listPolicies: empty,
				listOverrides: async (id) => {
					if (id === 22) await new Promise((r) => (doneOv22 = r));
					if (id === 33 && fail33) throw new Error('override read failed');
					return { results: [{ id }] };
				},
				calendar: async (id) => {
					if (id === 22) await new Promise((r) => (doneCal22 = r));
					if (id === 33 && fail33) throw new Error('calendar read failed');
					return { days: [{ date: '2026-12-26', weekday: 'Sat', schedule_id: id }] };
				},
			},
			workspaceApi: { listTeams: empty, listMembers: empty, orgDirectory: empty },
			notificationApi: { listChannels: empty },
		});
		await tick();
		const tab = state.schedulesTabRef.$.setupState;
		const snapshot = () => [
			state.selectedSchedule?.id,
			tab.overrides.map((o) => o.id),
			tab.calendarCardRef.$.setupState.calendarDays.map((d) => d.schedule_id),
		];
		assert.deepEqual(snapshot(), [11, [11], [11]]);
		// Switch 11 -> 22: pending state must NOT retain 11's overrides or calendar
		tab.selectSchedule(state.schedules[1]);
		await tick();
		assert.deepEqual(snapshot(), [22, [], []], 'Pending schedule 22 must clear schedule 11 overrides and calendar');
		// Rapid switch back 22 -> 11 before 22 finishes: late 22 response must NOT overwrite 11
		tab.selectSchedule(state.schedules[0]);
		await tick();
		doneCal22();
		doneOv22();
		await tick();
		assert.deepEqual(snapshot(), [11, [11], [11]], 'Late schedule 22 response must not overwrite schedule 11');
		// Switch to 33 when requests fail: must stay cleared rather than showing 11
		fail33 = true;
		tab.selectSchedule(state.schedules[2]);
		await tick();
		assert.deepEqual(snapshot(), [33, [], []], 'Failed schedule 33 load must keep overrides and calendar empty');
		app.unmount();
	}

	// 1c) S187-R2: Workspace switch immediately clears policies, channels, teams, members, and orgUsers before load resolves
	{
		let finishWs2;
		let curWs = 1;
		const list = async () => ({ results: [{ id: curWs }] });
		const { app, state, store } = mountSfcDir('oncall', ['OnCallCalendarCard', 'OnCallSchedulesTab'], {
			oncallApi: {
				listSchedules: async () => {
					if (curWs === 2) await new Promise((r) => (finishWs2 = r));
					return empty();
				},
				listPolicies: list,
			},
			workspaceApi: { listTeams: list, listMembers: list, orgDirectory: async () => ({ users: [{ id: curWs }] }) },
			notificationApi: { listChannels: list },
		});
		await tick();
		const poolIds = () =>
			[state.policies, state.channels, state.teams, state.members, state.orgUsers].map((rows) =>
				rows.map((r) => r.id)
			);
		assert.deepEqual(poolIds(), [[1], [1], [1], [1], [1]]);
		curWs = 2;
		store.activeWorkspaceId = 2;
		await tick();
		assert.deepEqual(
			poolIds(),
			[[], [], [], [], []],
			'Switching oncall workspace must immediately clear previous workspace pools while loading'
		);
		finishWs2();
		await tick();
		assert.deepEqual(poolIds(), [[2], [2], [2], [2], [2]]);
		app.unmount();
	}

	// 1d) S187-R2: Clearing workspace to null during a slow fetch ends loading mask immediately & ignores late resolve
	{
		let resolveWs2;
		let curWs = 1;
		const { store, app, state } = mountSfcDir('oncall', ['OnCallCalendarCard', 'OnCallSchedulesTab'], {
			oncallApi: {
				listSchedules: async () => {
					if (curWs === 2) await new Promise((r) => (resolveWs2 = r));
					return { results: [{ id: curWs, name: String(curWs), layers: [] }] };
				},
				listPolicies: empty,
				listOverrides: empty,
				calendar: async () => ({ days: [] }),
			},
			workspaceApi: { listTeams: empty, listMembers: empty, orgDirectory: empty },
			notificationApi: { listChannels: empty },
		});
		await tick();
		curWs = 2;
		store.activeWorkspaceId = 2;
		await tick();
		assert.equal(state.loading, true);
		store.activeWorkspaceId = null;
		await tick();
		assert.equal(state.loading, false, 'Clearing workspace during slow fetch must clear loading mask immediately');
		resolveWs2();
		await tick();
		assert.deepEqual(
			[state.loading, state.selectedSchedule, state.schedules],
			[false, null, []],
			'Late resolution from invalidated workspace must keep loading=false and empty state'
		);
		app.unmount();
	}

	// 1e) S187-R2: ServiceCalendarTab, MyOnCallTab & OnCallPoliciesTab isolate workspace scope across
	// single initial load, late responses, drawer/draft invalidation, A->B->A, null clear, and post-confirm delete
	{
		let releaseWs1Cal;
		let releaseWs1Shifts;
		let releaseWs2Cal;
		let releaseWs2Shifts;
		let resolvePolicyConfirm;
		let curWs = 1;
		let ws1CalCount = 0;
		let ws1ShiftsCount = 0;
		let ws2CalDelay = false;
		const calCalls = [];
		const shiftCalls = [];
		const writes = [];
		const { store, app, state } = mountSfcDir(
			'oncall',
			['ServiceCalendarTab', 'MyOnCallTab', 'OnCallPoliciesTab'],
			{
				oncallApi: {
					listSchedules: empty,
					listPolicies: async () => ({ results: [{ id: curWs * 100, name: `Policy ${curWs}`, steps: [] }], count: 1 }),
					removePolicy: async (id) => writes.push(['deletePolicy', store.activeWorkspaceId, id]),
					listCalendars: async () => {
						const id = curWs;
						calCalls.push(id);
						if (id === 1 && ++ws1CalCount === 1) {
							await new Promise((r) => (releaseWs1Cal = r));
						} else if (id === 2 && ws2CalDelay) {
							await new Promise((r) => (releaseWs2Cal = r));
						}
						return { results: [{ id, name: `Cal ${id}` }], count: 1 };
					},
					createCalendar: async (payload) => writes.push(['createCal', store.activeWorkspaceId, payload.name]),
					listCalendarExceptions: async (calId) => ({ results: [{ id: calId * 10 }], count: 1 }),
					checkCalendar: async (calId) => ({ matched: true, local_time: '10:00', reason: `ok-${calId}` }),
					myShifts: async () => {
						const id = curWs;
						shiftCalls.push(id);
						if (id === 1 && ++ws1ShiftsCount === 1) {
							await new Promise((r) => (releaseWs1Shifts = r));
						} else if (id === 2 && ws2CalDelay) {
							await new Promise((r) => (releaseWs2Shifts = r));
						}
						return { summary: { active_schedule_count: id }, active_now: [{ schedule_id: id }], shifts: [] };
					},
				},
				workspaceApi: { listTeams: empty, listMembers: empty, orgDirectory: empty },
				notificationApi: { listChannels: empty },
			},
			{
				confirmFn: () => new Promise((resolve) => {
					resolvePolicyConfirm = () => resolve(true);
				}),
			}
		);
		await tick();
		// Normal single initial load for workspace 1 (1 listCalendars, 1 myShifts)
		assert.deepEqual(calCalls, [1], 'ServiceCalendarTab must load once on initial mount');
		assert.deepEqual(shiftCalls, [1], 'MyOnCallTab must load once on initial mount');
		const calTab = () => state.serviceCalendarTabRef.$.setupState;
		const myTab = () => state.myOnCallTabRef.$.setupState;
		const polTab = () => state.policiesTabRef.$.setupState;

		// Switch 1 -> 2 before 1 resolves; then release late 1 -> must NOT overwrite 2
		curWs = 2;
		store.activeWorkspaceId = 2;
		await tick();
		assert.equal(calTab().calendars[0]?.id, 2);
		assert.equal(myTab().data?.active_now[0]?.schedule_id, 2);
		releaseWs1Cal();
		releaseWs1Shifts();
		await tick();
		assert.equal(calTab().calendars[0]?.id, 2, 'Late WS-1 calendars must not overwrite WS-2');
		assert.equal(myTab().data?.active_now[0]?.schedule_id, 2, 'Late WS-1 shifts must not overwrite WS-2');

		// Open exceptions drawer, dry-run preview, calendar create draft, and policy delete confirm on WS-2
		await calTab().openExceptionsDrawer({ id: 2, name: 'Cal 2' });
		await calTab().runDryRunCheck();
		assert.equal(calTab().exDrawerVisible, true);
		assert.equal(calTab().exceptions.length, 1);
		assert.ok(calTab().checkResult);
		calTab().openCreateCalendar();
		calTab().calForm.name = 'ws2 stale draft';
		const pendingPolicyDelete = polTab().deletePolicy({ id: 200, name: 'Policy 2' });

		// Switch 2 -> 1 (A->B->A): must immediately invalidate drawer/preview/draft and block stale writes
		curWs = 1;
		store.activeWorkspaceId = 1;
		await tick();
		assert.deepEqual(
			[calTab().exDrawerVisible, calTab().currentCal, calTab().exceptions.length, calTab().checkResult, calTab().calDialogVisible],
			[false, null, 0, null, false],
			'Switching workspace must reset exceptions drawer, dry-run preview, and calendar draft'
		);
		// Even programmatic stale submitCalendar + post-switch confirm resolve must write nothing
		await calTab().submitCalendar();
		resolvePolicyConfirm();
		await pendingPolicyDelete;
		assert.deepEqual(writes, [], 'Stale calendar draft and post-switch policy confirm must produce zero writes');

		// Second visit to WS-1 remains cleanly writable
		assert.equal(calTab().calendars[0]?.id, 1);
		assert.equal(myTab().data?.active_now[0]?.schedule_id, 1);
		calTab().openCreateCalendar();
		calTab().calForm.name = 'WS1 fresh calendar';
		await calTab().submitCalendar();
		assert.deepEqual(writes, [['createCal', 1, 'WS1 fresh calendar']]);

		// Clearing workspace to null during a slow WS-2 fetch clears loading masks immediately
		ws2CalDelay = true;
		curWs = 2;
		store.activeWorkspaceId = 2;
		await tick();
		assert.equal(calTab().loading, true);
		assert.equal(myTab().loading, true);
		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(
			[calTab().loading, calTab().calendars.length, myTab().loading, myTab().data],
			[false, 0, false, null],
			'Clearing workspace to null must immediately clear loading and data on ServiceCalendarTab & MyOnCallTab'
		);
		releaseWs2Cal();
		releaseWs2Shifts();
		await tick();
		assert.deepEqual(
			[calTab().loading, calTab().calendars.length, myTab().loading, myTab().data],
			[false, 0, false, null],
			'Late WS-2 response after null clear must stay cleared'
		);
		app.unmount();
	}

	// 1f) S187-R2: Same-workspace & A->B->A dialog session invalidation for Calendar, Exception & Policy forms
	for (const switchBack of [false, true]) {
		let finishCalSave;
		let finishExSave;
		let finishPolSave;
		let calSaveCount = 0;
		const { store, app, state } = mountSfcDir(
			'oncall',
			['ServiceCalendarTab', 'MyOnCallTab', 'OnCallPoliciesTab'],
			{
				oncallApi: {
					listSchedules: empty,
					listPolicies: empty,
					listCalendars: empty,
					listCalendarExceptions: empty,
					myShifts: async () => null,
					createCalendar: async () => {
						if (++calSaveCount === 1) await new Promise((r) => (finishCalSave = r));
						return { id: calSaveCount };
					},
					createCalendarException: async () => {
						await new Promise((r) => (finishExSave = r));
						return { id: 1 };
					},
					createPolicy: async () => {
						await new Promise((r) => (finishPolSave = r));
						return { id: 1 };
					},
				},
				workspaceApi: { listTeams: empty, listMembers: empty, orgDirectory: empty },
				notificationApi: { listChannels: empty },
			}
		);
		await tick();
		const calTab = () => state.serviceCalendarTabRef.$.setupState;
		const polTab = () => state.policiesTabRef.$.setupState;

		// Calendar form: slow save -> Cancel -> optional A->B->A -> reopen fresh -> old save settles without closing fresh
		calTab().openCreateCalendar();
		calTab().calForm.name = 'old-cal';
		const pendingCal = calTab().submitCalendar();
		assert.equal(calTab().calSubmitting, true);
		calTab().calDialogVisible = false;
		await tick();
		if (switchBack) {
			store.activeWorkspaceId = 2;
			await tick();
			store.activeWorkspaceId = 1;
			await tick();
		}
		calTab().openCreateCalendar();
		calTab().calForm.name = 'fresh-cal';
		finishCalSave();
		await pendingCal;
		await tick();
		assert.deepEqual(
			[calTab().calDialogVisible, calTab().calForm.name, calTab().calSubmitting],
			[true, 'fresh-cal', false],
			`Earlier calendar save must not close fresh draft (switchBack=${switchBack})`
		);
		// Normal save on fresh draft still closes cleanly
		await calTab().submitCalendar();
		assert.deepEqual([calTab().calDialogVisible, calTab().calSubmitting], [false, false]);

		if (!switchBack) {
			// Exception form in same workspace: slow save -> Cancel -> reopen fresh -> old save settles without closing
			await calTab().openExceptionsDrawer({ id: 11, name: 'Cal 11' });
			calTab().openCreateException();
			calTab().exForm.date = '2026-12-26';
			const pendingEx = calTab().submitException();
			assert.equal(calTab().exSubmitting, true);
			calTab().exDialogVisible = false;
			await tick();
			calTab().openCreateException();
			calTab().exForm.date = '2026-12-31';
			finishExSave();
			await pendingEx;
			await tick();
			assert.deepEqual(
				[calTab().exDialogVisible, calTab().exForm.date, calTab().exSubmitting],
				[true, '2026-12-31', false],
				'Earlier exception save must not close fresh exception draft'
			);

			// Policy form in same workspace: slow save -> Cancel -> reopen fresh -> old save settles without closing
			polTab().openCreatePolicy();
			polTab().policyForm.name = 'old-policy';
			const pendingPol = polTab().submitPolicy();
			assert.equal(polTab().policySubmitting, true);
			polTab().policyDialogVisible = false;
			await tick();
			polTab().openCreatePolicy();
			polTab().policyForm.name = 'fresh-policy';
			finishPolSave();
			await pendingPol;
			await tick();
			assert.deepEqual(
				[polTab().policyDialogVisible, polTab().policyForm.name, polTab().policySubmitting],
				[true, 'fresh-policy', false],
				'Earlier policy save must not close fresh policy draft'
			);
		}
		app.unmount();
	}

	// 2b) S187-R1: Delayed A -> B -> A switch keeps A writable with correct data
	{
		let finishB;
		const writes = [];
		const { app, state } = mountSfcDir('workspaces', ['WorkspaceMembersTab', 'WorkspacePolicyTab'], {
			workspaceApi: {
				list: async () => ({ results: [1, 2].map((id) => ({ id, my_role: 'admin' })) }),
				listMembers: empty,
				listTeams: empty,
				orgDirectory: empty,
				getRbacGrants: async (id) => {
					if (id === 2) await new Promise((r) => (finishB = r));
					return {
						workspace_id: id,
						grants: [10, 11].map((n) => ({ subject_id: n * id, subject_type: 'role', role_code: 'viewer' })),
					};
				},
				updateRbacGrants: async (id, grants) => {
					writes.push([id, grants.map((g) => g.subject_id)]);
					return { workspace_id: id, grants };
				},
				getAlertPolicy: async (id) => ({
					workspace_id: id,
					policy: { min_comment_length: id },
					capabilities: { can_configure: true },
				}),
				updateAlertPolicy: async (id, p) => writes.push([id, p.min_comment_length]),
			},
		});
		await tick();
		const bPromise = state.selectWorkspace(2);
		await state.selectWorkspace(1);
		finishB();
		await bPromise;
		await tick();
		await state.policyTabRef.$.setupState.saveAlertPolicy();
		await state.membersTabRef.$.setupState.deleteGrant(state.rbacGrants[0]);
		assert.deepEqual(writes, [[1, 1], [1, [11]]], 'A->B(delayed)->A must keep workspace 1 writable with its own data');
		app.unmount();
	}

	// 2) S187-R1: Late out-of-order policy response cannot overwrite workspace 3
	{
		let releaseWs2;
		const writes = [];
		const { state, app } = mountSfcDir('workspaces', ['WorkspaceMembersTab', 'WorkspacePolicyTab'], {
			workspaceApi: {
				list: async () => ({ results: [1, 2, 3].map((id) => ({ id, my_role: 'admin' })) }),
				listMembers: empty,
				listTeams: empty,
				orgDirectory: empty,
				getRbacGrants: async (id) => ({ workspace_id: id, grants: [] }),
				getAlertPolicy: async (id) => {
					if (id === 2) await new Promise((r) => (releaseWs2 = r));
					return { workspace_id: id, policy: { min_comment_length: id }, capabilities: { can_configure: true } };
				},
				updateAlertPolicy: async (id, p) => writes.push([id, p.min_comment_length]),
			},
		});
		await tick();
		const earlier = state.selectWorkspace(2);
		await state.selectWorkspace(3);
		releaseWs2();
		await earlier;
		await tick();
		const policy = state.policyTabRef.$.setupState;
		assert.equal(policy.policyCanConfigure, true);
		await policy.saveAlertPolicy();
		assert.deepEqual(writes, [[3, 3]], 'Workspace 3 save must only write workspace 3 policy');
		app.unmount();
	}

	// 3) S187-R1: Failed grants/policy read invalidates stale writes AND post-confirm workspace switch aborts delete
	for (const failed of ['policy', 'grants']) {
		const writes = [];
		let failWs2 = true;
		const { state, app } = mountSfcDir('workspaces', ['WorkspaceMembersTab', 'WorkspacePolicyTab'], {
			workspaceApi: {
				list: async () => ({ results: [1, 2].map((id) => ({ id, my_role: 'admin' })) }),
				listMembers: empty,
				listTeams: empty,
				orgDirectory: empty,
				getRbacGrants: async (id) => {
					if (id === 2 && failed === 'grants' && failWs2) throw new Error('read unavailable');
					return {
						workspace_id: id,
						grants: id === 1
							? [10, 11].map((subject_id) => ({ subject_id, subject_type: 'role', role_code: 'admin' }))
							: [{ subject_id: 99, subject_type: 'dept', role_code: 'viewer' }],
					};
				},
				updateRbacGrants: async (id, grants) => {
					writes.push([id, grants.map((g) => g.subject_id)]);
					return { grants };
				},
				getAlertPolicy: async (id) => {
					if (id === 2 && failed === 'policy' && failWs2) throw new Error('read unavailable');
					return { workspace_id: id, policy: { min_comment_length: id }, capabilities: { can_configure: true } };
				},
				updateAlertPolicy: async (id, p) => writes.push([id, p.min_comment_length]),
			},
		});
		await tick();
		await state.selectWorkspace(2).catch((err) => assert.match(err.message, /read unavailable/));
		await tick();
		const policy = state.policyTabRef.$.setupState;
		if (failed === 'policy') {
			assert.equal(policy.policyCanConfigure, false, 'Failed policy read must disable writable state');
			await policy.saveAlertPolicy();
		} else {
			assert.equal(state.rbacGrants.length, 0, 'Failed grants read must clear stale grants');
			await state.membersTabRef.$.setupState.deleteGrant({ subject_id: 10, subject_type: 'role', role_code: 'admin' });
		}
		assert.deepEqual(writes, [], `Failed ${failed} read must produce zero cross-workspace writes`);
		// Normal recovery on workspace 2 once read succeeds
		failWs2 = false;
		await state.selectWorkspace(2);
		await tick();
		if (failed === 'policy') {
			await policy.saveAlertPolicy();
			assert.deepEqual(writes, [[2, 2]], 'Authorized workspace 2 policy save must succeed after clean load');
		} else {
			await state.membersTabRef.$.setupState.deleteGrant(state.rbacGrants[0]);
			assert.deepEqual(writes, [[2, []]], 'Authorized workspace 2 grant update must succeed after clean load');
		}
		app.unmount();
	}

	// 4) S187-R1: Confirm dialog open on WS 1, user switches to WS 2 before clicking OK -> zero PUT to WS 2
	{
		let resolveConfirm;
		const writes = [];
		const { state, app } = mountSfcDir(
			'workspaces',
			['WorkspaceMembersTab', 'WorkspacePolicyTab'],
			{
				workspaceApi: {
					list: async () => ({ results: [1, 2].map((id) => ({ id, my_role: 'admin' })) }),
					listMembers: empty,
					listTeams: empty,
					orgDirectory: empty,
					getRbacGrants: async (id) => ({
						workspace_id: id,
						grants: [{ subject_id: id * 10, subject_type: 'role', role_code: 'admin' }],
					}),
					updateRbacGrants: async (id, grants) => {
						writes.push([id, grants.map((g) => g.subject_id)]);
						return { grants };
					},
					getAlertPolicy: async (id) => ({
						workspace_id: id,
						policy: { min_comment_length: id },
						capabilities: { can_configure: true },
					}),
				},
			},
			{
				confirmFn: () => new Promise((resolve) => {
					resolveConfirm = () => resolve(true);
				}),
			}
		);
		await tick();
		const pendingDelete = state.membersTabRef.$.setupState.deleteGrant(state.rbacGrants[0]);
		await state.selectWorkspace(2);
		await tick();
		resolveConfirm();
		await pendingDelete;
		assert.deepEqual(writes, [], 'Confirm resolving after workspace switch must NOT write to new workspace');
		app.unmount();
	}

	// 5) Drawer mount regression: AlertDetailBody.vue must not destructure undefined oldValue in `{ immediate: true }` watch
	{
		const alertBodySrc = fs.readFileSync(
			path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertDetailBody.vue'),
			'utf8'
		);
		const { descriptor } = parse(alertBodySrc, { filename: 'AlertDetailBody.vue' });
		const script = compileScript(descriptor, { id: 's187_alert_detail_body' });
		const tpl = compileTemplate({
			source: descriptor.template.content,
			filename: 'AlertDetailBody.vue',
			id: 's187_alert_detail_body',
			compilerOptions: { bindingMetadata: script.bindings },
		});
		assert.deepEqual(tpl.errors, [], 'AlertDetailBody template must compile cleanly');
		const js = ts.transpile(script.content, {
			target: ts.ScriptTarget.ES2021,
			module: ts.ModuleKind.CommonJS,
			esModuleInterop: true,
		});
		const out = {};
		const stub = { render() { return null; } };
		new Function('exports', 'require', js)(out, (id) => {
			if (id === 'vue') return vue;
			if (id === 'vue-i18n') return { useI18n: () => ({ t: (k) => k }) };
			if (id === 'vue-router') return { useRouter: () => ({ push() {} }) };
			if (id === '@element-plus/icons-vue') return { ArrowDown: stub };
			if (id.includes('/utils/ruleDraftPrefill'))
				return {
					buildMatchersFromAlert: () => [],
					buildSuggestedRuleName: () => '',
					getRuleDraftRouteLocation: () => ({ path: '/', query: {} }),
					saveRuleDraftPrefill: () => ({}),
				};
			if (id.includes('/stores/workspace'))
				return { useWorkspaceStore: () => vue.reactive({ activeWorkspaceId: 1 }) };
			if (id.includes('/api/bubusentry/alert'))
				return { alertApi: { decisionTrace: async () => ({ stages: [] }) } };
			if (id.endsWith('.vue')) return stub;
			throw new Error(`Unexpected import in AlertDetailBody mount test: ${id}`);
		});
		const tplOut = {};
		new Function(
			'exports',
			'require',
			ts.transpile(tpl.code, {
				target: ts.ScriptTarget.ES2021,
				module: ts.ModuleKind.CommonJS,
				esModuleInterop: true,
			})
		)(tplOut, (id) => (id === 'vue' ? vue : stub));
		const comp = { ...out.default, render: tplOut.render };
		const app = renderer.createApp({
			render: () =>
				vue.h(comp, {
					selectedAlert: {
						id: 42,
						title: 'High CPU',
						severity: 'P1',
						labels_json: { env: 'prod' },
						integration_name: 'prom',
						host: 'node-1',
						trigger_count: 1,
						first_fired_at: '',
						last_fired_at: '',
						handling_status: 'open',
					},
					loading: false,
					total: 1,
					canHandle: true,
					canConfigure: true,
					canManageLabels: true,
					checkedAlertIds: [],
					hasCheckedOpenAlerts: false,
					hasCheckedClosedAlerts: false,
					escalating: false,
					selectedLabels: [],
					detailError: '',
					activeDetailTab: 'logs',
					actionLogs: [],
					rawEvents: [],
					canEditActionLog: () => false,
					getActionTypeLabel: () => '',
					getInhibitedSourceTooltip: () => '',
					resolveTagMeta: () => null,
					resolveTagStyle: () => undefined,
					isLabelSelected: () => false,
				}),
		});
		app.directive('loading', {});
		app.config.errorHandler = (err) => {
			throw err;
		};
		app.config.warnHandler = () => {};
		app.mount({ children: [] });
		await tick();
		app.unmount();
	}

	// Repo-wide static guard: no `watch(..., (newVal, [oldVal]) => ..., { immediate: true })` anywhere in web/src
	const webSrcWalk = (dir, out = []) => {
		for (const ent of fs.readdirSync(dir, { withFileTypes: true })) {
			const full = path.join(dir, ent.name);
			if (ent.isDirectory()) webSrcWalk(full, out);
			else if (/\.(vue|ts)$/.test(ent.name)) out.push(full);
		}
		return out;
	};
	for (const file of webSrcWalk(path.join(repoRoot, 'web/src'))) {
		const src = fs.readFileSync(file, 'utf8');
		const matches = src.matchAll(/watch\([\s\S]*?immediate\s*:\s*true[\s\S]*?\)/g);
		for (const m of matches) {
			assert.equal(
				/,\s*\[[^\]]+\]\s*\)\s*=>/.test(m[0]),
				false,
				`${path.relative(repoRoot, file)} must not destructure array oldValue inside immediate watch`
			);
		}
	}
}

async function testSprint188Batch3VueSfcSplitRegressions() {
	const { createRequire } = await import('node:module');
	const requireWeb = createRequire(new URL('../web/package.json', import.meta.url));
	const vue = requireWeb('vue');
	const { parse, compileScript, compileTemplate } = requireWeb('vue/compiler-sfc');
	const ts = requireWeb('typescript');
	const tick = () => new Promise((resolve) => setImmediate(resolve));

	const renderer = vue.createRenderer({
		createElement: (tag) => ({ tag, children: [] }),
		createText: (text) => ({ text }),
		createComment: () => ({}),
		insert(el, parent, anchor) {
			el.parent = parent;
			const i = parent.children.indexOf(anchor);
			parent.children.splice(i < 0 ? parent.children.length : i, 0, el);
		},
		remove(el) {
			if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1);
		},
		parentNode: (el) => el.parent,
		nextSibling: (el) => el.parent?.children[el.parent.children.indexOf(el) + 1],
		setText(el, text) {
			el.text = text;
		},
		setElementText(el, text) {
			el.text = text;
		},
		patchProp() {},
	});

	const stub = { render() { return null; } };
	const passthroughStub = {
		render() {
			return this.$slots.default ? this.$slots.default() : null;
		},
	};

	function compileSfc(relPath, mocks) {
		const filename = path.basename(relPath);
		const source = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const id = `s188_${relPath.replace(/[^a-zA-Z0-9]/g, '_')}`;
		const { descriptor } = parse(source, { filename });
		const script = compileScript(descriptor, { id });
		const tpl = compileTemplate({
			source: descriptor.template.content,
			filename,
			id,
			compilerOptions: { bindingMetadata: script.bindings },
		});
		assert.deepEqual(tpl.errors, [], `${relPath} template must compile cleanly`);
		const evaluate = (code) => {
			const out = {};
			const js = ts.transpile(code, {
				target: ts.ScriptTarget.ES2021,
				module: ts.ModuleKind.CommonJS,
				esModuleInterop: true,
			});
			new Function('exports', 'require', js)(out, (reqId) => {
				if (reqId in mocks) return mocks[reqId];
				if (reqId.endsWith('.vue')) return stub;
				throw new Error(`Unexpected import in S18.8-03 SFC test (${relPath}): ${reqId}`);
			});
			return out;
		};
		return { ...evaluate(script.content).default, render: evaluate(tpl.code).render };
	}

	function mountComp(comp, props = {}) {
		const app = renderer.createApp({
			render: () => vue.h(comp, props),
		});
		app.directive('loading', {});
		for (const tag of [
			'el-tabs', 'el-tab-pane', 'el-dialog', 'el-drawer', 'el-form-item',
			'el-row', 'el-col', 'el-card', 'el-dropdown',
			'el-dropdown-menu', 'el-dropdown-item', 'el-alert', 'el-tooltip',
		]) {
			app.component(tag, passthroughStub);
		}
		app.component('el-form', {
			methods: {
				validate: async () => true,
				clearValidate() {},
			},
			render() {
				return this.$slots.default ? this.$slots.default() : null;
			},
		});
		app.component('el-table', stub);
		app.component('el-table-column', stub);
		app.config.errorHandler = (err) => { throw err; };
		app.config.warnHandler = () => {};
		const root = app.mount({ children: [] });
		return { app, root };
	}

	// 1) AIOps Config (config.vue + AiStrategyConfigTab + AiCorrelationConfigTab):
	//    WS 1 slow load + WS 1 slow save -> switch to WS 2 -> WS 1 late responses never overwrite WS 2; WS -> null clears loading & state
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_configure: true },
			fetchPermissions: async () => {},
		});
		let releaseWs1Settings;
		let releaseWs1Corr;
		let releaseWs1Save;
		const mocks = {
			vue,
			'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({ push() {}, replace() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/api/bubusentry/aiops': {
				aiopsApi: {
					catalog: async () => ({ builtin_agent_tools: [], default_redaction_rules: [] }),
					listProviders: async () => ({ results: [{ id: store.activeWorkspaceId * 10, name: `P-${store.activeWorkspaceId}` }] }),
					listAgentTools: async () => ({ results: [] }),
					getSettings: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Settings = r));
						return { incident_title_style: `STYLE-WS-${ws}`, auto_daily_quota: ws * 100 };
					},
					updateSettings: async (payload) => {
						await new Promise((r) => (releaseWs1Save = r));
						return { ...payload, incident_title_style: 'STALE-SAVED-WS-1' };
					},
					updateAgentTool: async (_id, data) => data,
				},
			},
			'/@/api/bubusentry/insights': {
				insightApi: {
					getConfig: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Corr = r));
						return { change_window_before_minutes: ws * 15, similar_lookback_days: ws * 30 };
					},
					updateConfig: async (payload) => payload,
				},
			},
		};
		mocks['./AiStrategyConfigTab.vue'] = compileSfc('web/src/views/bubusentry/aiops/AiStrategyConfigTab.vue', mocks);
		mocks['./AiCorrelationConfigTab.vue'] = compileSfc('web/src/views/bubusentry/aiops/AiCorrelationConfigTab.vue', mocks);
		const configComp = compileSfc('web/src/views/bubusentry/aiops/config.vue', mocks);
		const { app, root } = mountComp(configComp);
		await tick();
		const cfgState = root.$.subTree.component.setupState;
		const stratState = cfgState.strategyTabRef.$.setupState;
		const corrState = cfgState.correlationTabRef.$.setupState;
		// Start slow WS 1 save while WS 1 load is also pending
		const staleSave = stratState.saveAiSettings();
		// Switch to WS 2 immediately
		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(stratState.aiSettings.incident_title_style, 'STYLE-WS-2', 'WS 2 strategy settings must load cleanly');
		assert.equal(corrState.corrForm.change_window_before_minutes, 30, 'WS 2 correlation settings must load cleanly');
		// Release delayed WS 1 load + save responses
		releaseWs1Settings();
		releaseWs1Corr();
		releaseWs1Save();
		await staleSave;
		await tick();
		assert.equal(stratState.aiSettings.incident_title_style, 'STYLE-WS-2', 'Late WS 1 load/save must NOT overwrite WS 2 strategy form');
		assert.equal(corrState.corrForm.change_window_before_minutes, 30, 'Late WS 1 load must NOT overwrite WS 2 correlation form');
		assert.equal(stratState.settingsSaving, false);
		// Switch to null workspace -> immediately clears values & loading
		store.activeWorkspaceId = null;
		await tick();
		assert.equal(stratState.aiSettings.incident_title_style, '', 'Null workspace must reset strategy form');
		assert.equal(stratState.settingsLoading, false, 'Null workspace must clear strategy loading');
		assert.equal(corrState.corrLoading, false, 'Null workspace must clear correlation loading');
		app.unmount();
	}

	// 2) Analytics (analytics/index.vue + AnalyticsCleanupDialog.vue):
	//    WS switch closes dialog & clears preview/policy; late WS 1 overview/policy cannot overwrite WS 2; same-WS cancel->reopen isolates session
	{
		const hadWindow = 'window' in globalThis;
		const prevWindow = globalThis.window;
		globalThis.window = { addEventListener() {}, removeEventListener() {} };
		try {
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_configure: true },
			fetchPermissions: async () => {},
		});
		let releaseWs1Overview;
		let releaseWs1Policy;
		let releasePreview1;
		const mocks = {
			vue,
			'vue-router': { useRouter: () => ({ push() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (k) => k, locale: vue.ref('zh-cn') }) },
			echarts: { init: () => ({ setOption() {}, resize() {}, dispose() {} }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
			'/@/constants/bubusentry': { SEVERITY_COLORS: { P0: '#f00', P1: '#f80', P2: '#fa0', P3: '#0af', P4: '#888' } },
			'/@/utils/bubusentryFormat': { formatDuration: String },
			'/@/utils/appearance': { resolvedIsDark: vue.ref(false) },
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/api/bubusentry/incident': { incidentApi: { mySummary: async () => null } },
			'/@/api/bubusentry/workspace': {
				workspaceApi: {
					getAlertPolicy: async (wsId) => {
						if (wsId === 1) await new Promise((r) => (releaseWs1Policy = r));
						return { policy: { retention: { enabled: true, raw_event_days: wsId * 10 } } };
					},
					updateAlertPolicy: async () => ({}),
				},
			},
			'/@/api/bubusentry/analytics': {
				analyticsApi: {
					overview: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Overview = r));
						return {
							noise_reduction_rate: ws * 10,
							total_signals: ws * 100,
							alerts_total: ws * 10,
							incidents_total: ws,
							avg_mtta_seconds: 10,
							p95_mtta_seconds: 20,
							avg_mttr_seconds: 30,
							p95_mttr_seconds: 40,
							silenced_alerts: 0,
							inhibited_alerts: 0,
							dedup_rate: 50,
							open_incidents: ws,
							resolved_incidents: 0,
							notification_total: 0,
							notification_success_rate: 100,
							severity_distribution: { P0: 0, P1: 0, P2: 0, P3: 0, P4: 0 },
						};
					},
					trend: async () => ({ series: [] }),
					topNoise: async () => ({ top_titles: [], top_hosts: [], top_integrations: [] }),
					teamPerformance: async () => ({ teams: [], responders: [] }),
					exportTeamPerformanceCsv: async () => new Blob([]),
					runCleanup: async () => {
						await new Promise((r) => (releasePreview1 = r));
						return { raw_events_candidates: 999, notification_logs_candidates: 0, closed_alerts_candidates: 0, cutoffs: {} };
					},
				},
			},
		};
		mocks['./AnalyticsCleanupDialog.vue'] = compileSfc('web/src/views/bubusentry/analytics/AnalyticsCleanupDialog.vue', mocks);
		mocks['./AnalyticsTopNoiseCard.vue'] = { render() { return null; } };
		const analyticsComp = compileSfc('web/src/views/bubusentry/analytics/index.vue', mocks);
		const { app, root } = mountComp(analyticsComp);
		await tick();
		const anState = root.$.subTree.component.setupState;
		const dlgState = anState.cleanupDialogRef.$.setupState;
		const openWs1 = dlgState.open();
		assert.equal(dlgState.visible, true);
		// Switch workspace 1 -> 2 while WS 1 overview & policy are pending
		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(dlgState.visible, false, 'Workspace switch must immediately close AnalyticsCleanupDialog');
		assert.equal(anState.overview?.noise_reduction_rate, 20, 'WS 2 overview must render cleanly');
		releaseWs1Overview();
		releaseWs1Policy();
		await openWs1;
		await tick();
		assert.equal(anState.overview?.noise_reduction_rate, 20, 'Late WS 1 overview must NOT overwrite WS 2');
		// Same-workspace cancel -> reopen must invalidate stale previewCleanup
		await dlgState.open();
		assert.equal(dlgState.retentionForm.raw_event_days, 20);
		const stalePreview = dlgState.previewCleanup();
		dlgState.close();
		await dlgState.open();
		releasePreview1();
		await stalePreview;
		await tick();
		assert.equal(dlgState.cleanupPreview, null, 'Stale previewCleanup from closed session must NOT pollute reopened dialog');
		assert.equal(dlgState.cleanupPreviewLoading, false);
		// Switch to null clears overview & loading
		store.activeWorkspaceId = null;
		await tick();
		assert.equal(anState.overview, null);
		assert.equal(anState.loading, false);
		app.unmount();
		} finally {
			if (hadWindow) globalThis.window = prevWindow;
			else delete globalThis.window;
		}
	}

	// 3) System Role (RoleFormDialog + RoleMembersDrawer) & System User (UserResetPasswordDialog):
	//    Same-session cancel->reopen never closes freshly opened form; role switch isolates member list
	{
		let releaseRoleSave;
		const roleMocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'./api': {
				UpdateObj: async () => { await new Promise((r) => (releaseRoleSave = r)); return {}; },
				AddObj: async () => ({}),
				getRoleUsers: async () => ({ data: [], total: 0 }),
				addRoleUsers: async () => ({}),
				removeRoleUsers: async () => ({}),
			},
		};
		const roleFormComp = compileSfc('web/src/views/system/role/RoleFormDialog.vue', roleMocks);
		const { app: appRf, root: rootRf } = mountComp(roleFormComp);
		const rfState = rootRf.$.subTree.component.setupState;
		rfState.formRef = { validate: async () => true, clearValidate() {} };
		rfState.openEdit({ id: 7, name: 'Ops', key: 'ops', sort: 1, status: true, description: '' });
		const slowSave = rfState.save();
		await tick();
		rfState.close();
		rfState.openCreate();
		rfState.form.name = 'FreshDraft';
		releaseRoleSave();
		await slowSave;
		await tick();
		assert.equal(rfState.visible, true, 'Stale RoleFormDialog save must NOT close freshly reopened create draft');
		assert.equal(rfState.form.name, 'FreshDraft');
		assert.equal(rfState.saving, false);
		appRf.unmount();

		let releaseRole10;
		const drawerMocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'./api': {
				getRoleUsers: async (params) => {
					if (params.role_id === 10) await new Promise((r) => (releaseRole10 = r));
					return { data: [{ id: params.role_id * 100, name: `U-${params.role_id}` }], total: 1 };
				},
				addRoleUsers: async () => ({}),
				removeRoleUsers: async () => ({}),
			},
		};
		const drawerComp = compileSfc('web/src/views/system/role/RoleMembersDrawer.vue', drawerMocks);
		const { app: appRd, root: rootRd } = mountComp(drawerComp);
		const rdState = rootRd.$.subTree.component.setupState;
		rdState.open({ id: 10, name: 'Role10' });
		rdState.open({ id: 20, name: 'Role20' });
		await tick();
		assert.equal(rdState.memberRows[0]?.name, 'U-20');
		releaseRole10();
		await tick();
		assert.equal(rdState.memberRows[0]?.name, 'U-20', 'Late Role 10 members response must NOT overwrite Role 20');
		appRd.unmount();

		let releasePwdSave;
		const pwdMocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
			'ts-md5': { Md5: { hashStr: (s) => `md5:${s}` } },
			'./api': {
				resetCustomPassword: async () => { await new Promise((r) => (releasePwdSave = r)); return {}; },
			},
		};
		const pwdComp = compileSfc('web/src/views/system/user/UserResetPasswordDialog.vue', pwdMocks);
		const { app: appPwd, root: rootPwd } = mountComp(pwdComp);
		const pwdState = rootPwd.$.subTree.component.setupState;
		pwdState.open({ id: 1, username: 'alice' });
		pwdState.form.newPassword = 'Password123';
		pwdState.form.newPassword2 = 'Password123';
		const slowPwd = pwdState.submit();
		pwdState.close();
		pwdState.open({ id: 2, username: 'bob' });
		pwdState.form.newPassword = 'FreshPwd999';
		releasePwdSave();
		await slowPwd;
		await tick();
		assert.equal(pwdState.visible, true, 'Stale password reset must NOT close freshly opened dialog for Bob');
		assert.equal(pwdState.targetUser?.username, 'bob');
		assert.equal(pwdState.form.newPassword, 'FreshPwd999');
		assert.equal(pwdState.saving, false);
		appPwd.unmount();

		// S188-03-R1: UserImportDialog cancel -> reopen -> stale upload success/error must NOT close new dialog, clear files, clobber uploading, or pop stale toast
		const importToasts = { success: [], error: [] };
		let importClearCalls = 0;
		let importedEmits = 0;
		const importMocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': {
				ElMessage: {
					success: (m) => importToasts.success.push(m),
					error: (m) => importToasts.error.push(m),
					warning() {},
				},
			},
			'./api': { downloadImportTemplate() {}, downloadUpdateTemplate() {} },
			'/@/utils/baseUrl': { getBaseURL: () => '/' },
			'/@/utils/storage': { Session: { get: () => 'tok' } },
		};
		const importComp = compileSfc('web/src/views/system/user/UserImportDialog.vue', importMocks);
		const appImp = renderer.createApp({
			render: () => vue.h(importComp, { onImported: () => { importedEmits += 1; } }),
		});
		appImp.directive('loading', {});
		appImp.component('el-dialog', passthroughStub);
		appImp.component('el-upload', {
			methods: {
				submit() {},
				clearFiles() { importClearCalls += 1; },
			},
			render() { return this.$slots.default ? this.$slots.default() : null; },
		});
		appImp.config.errorHandler = (err) => { throw err; };
		appImp.config.warnHandler = () => {};
		const rootImp = appImp.mount({ children: [] });
		const impState = rootImp.$.subTree.component.setupState;

		// Session 1: start two slow uploads (uid 101 will succeed late; uid 102 will fail late)
		impState.open();
		impState.handleBeforeUpload({ uid: 101 });
		impState.handleBeforeUpload({ uid: 102 });
		assert.equal(impState.uploading, true);
		// User cancels and reopens, then starts a fresh upload (uid 201)
		impState.close();
		impState.open();
		const clearsAfterReopen = importClearCalls;
		impState.handleBeforeUpload({ uid: 201 });
		assert.equal(impState.visible, true);
		assert.equal(impState.uploading, true);

		// Late stale success (101) & stale error (102) arrive while 201 is active
		impState.handleUploadSuccess({ code: 2000 }, { uid: 101 });
		impState.handleUploadError(new Error('network timeout'), { uid: 102 });
		assert.equal(impState.visible, true, 'Stale upload success must NOT close reopened UserImportDialog');
		assert.equal(impState.uploading, true, 'Stale upload success/error must NOT clear active uploading state');
		assert.equal(importClearCalls, clearsAfterReopen, 'Stale upload success must NOT clear newly selected files');
		assert.deepEqual(importToasts.success, [], 'Stale upload success must NOT pop success toast over reopened session');
		assert.deepEqual(importToasts.error, [], 'Stale upload error must NOT pop error toast over reopened session');
		assert.equal(importedEmits, 1, 'Successful server import may still trigger list refresh');

		// Current session upload (201) succeeds -> closes dialog, clears files, resets uploading, shows success toast
		impState.handleUploadSuccess({ code: 2000 }, { uid: 201 });
		assert.equal(impState.visible, false, 'Current session upload success must close dialog');
		assert.equal(impState.uploading, false);
		assert.equal(importClearCalls, clearsAfterReopen + 2, 'Current upload success + close sync watcher clear files cleanly');
		assert.equal(importToasts.success.length, 1);
		assert.equal(importedEmits, 2);

		// Fallback path without uploadFile uid: open -> beforeUpload() -> close -> open -> stale success ignored
		impState.open();
		impState.handleBeforeUpload();
		impState.close();
		impState.open();
		const clearsFallback = importClearCalls;
		impState.handleUploadSuccess({ code: 2000 });
		assert.equal(impState.visible, true, 'Fallback stale upload without uid must NOT close reopened dialog');
		assert.equal(importClearCalls, clearsFallback);
		assert.equal(importToasts.success.length, 1);
		appImp.unmount();
	}

	// 4) Workflows (workflows/index.vue + WorkflowRulesTab + WorkflowExecutionsTab):
	//    WS 1 slow list -> switch WS 2 -> late WS 1 never overwrites; WS -> null immediately clears lists & loading
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_configure: true },
			fetchPermissions: async () => {},
		});
		let releaseWs1Wf;
		const empty = async () => ({ results: [], count: 0 });
		const wfMocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/api/bubusentry/aiops': { aiopsApi: { listProviders: empty, getProvider: async () => ({}) } },
			'/@/api/bubusentry/oncall': { notificationApi: { listChannels: empty, getChannel: async () => ({}) } },
			'/@/api/bubusentry/openplatform': { openplatformApi: { listConnectors: empty, getConnector: async () => ({}) } },
			'/@/api/bubusentry/statuspage': { statusPageApi: { listPages: empty, getPage: async () => ({}) } },
			'/@/api/bubusentry/workspace': { workspaceApi: { listTeams: async () => [], listMembers: async () => [] } },
			'/@/api/bubusentry/workflows': {
				workflowsApi: {
					catalog: async () => ({ triggers: [], actions: [] }),
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Wf = r));
						return { results: [{ id: ws * 10, name: `WF-WS-${ws}`, trigger_event: 'incident.created', is_active: true }], count: 1 };
					},
					listExecutions: async () => ({ results: [{ id: store.activeWorkspaceId * 100, workflow_name: `EX-${store.activeWorkspaceId}`, status: 'succeeded' }], count: 1 }),
					getExecution: async (id) => ({ id }),
					resolveReview: async () => ({}),
					update: async () => ({}),
					remove: async () => ({}),
				},
			},
		};
		const closableStub = { methods: { close() {} }, render() { return null; } };
		wfMocks['./WorkflowEditorDrawer.vue'] = closableStub;
		wfMocks['./WorkflowDryRunDialog.vue'] = closableStub;
		wfMocks['./WorkflowRulesTab.vue'] = compileSfc('web/src/views/bubusentry/workflows/WorkflowRulesTab.vue', wfMocks);
		wfMocks['./WorkflowExecutionsTab.vue'] = compileSfc('web/src/views/bubusentry/workflows/WorkflowExecutionsTab.vue', wfMocks);
		const wfComp = compileSfc('web/src/views/bubusentry/workflows/index.vue', wfMocks);
		const { app, root } = mountComp(wfComp);
		await tick();
		const wfState = root.$.subTree.component.setupState;
		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(wfState.workflows[0]?.name, 'WF-WS-2');
		releaseWs1Wf();
		await tick();
		assert.equal(wfState.workflows[0]?.name, 'WF-WS-2', 'Late WS 1 workflows response must NOT overwrite WS 2');
		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(wfState.workflows, []);
		assert.equal(wfState.loading, false, 'Null workspace must immediately clear workflows loading');
		assert.equal(wfState.execLoading, false, 'Null workspace must immediately clear executions loading');
		app.unmount();
	}
}

async function testSprint188Batch4VueSfcSplitRegressions() {
	const { createRequire } = await import('node:module');
	const requireWeb = createRequire(new URL('../web/package.json', import.meta.url));
	const vue = requireWeb('vue');
	const { parse, compileScript, compileTemplate } = requireWeb('vue/compiler-sfc');
	const ts = requireWeb('typescript');
	const tick = () => new Promise((resolve) => setImmediate(resolve));

	const renderer = vue.createRenderer({
		createElement: (tag) => ({ tag, children: [] }),
		createText: (text) => ({ text }),
		createComment: () => ({}),
		insert(el, parent, anchor) {
			el.parent = parent;
			const i = parent.children.indexOf(anchor);
			parent.children.splice(i < 0 ? parent.children.length : i, 0, el);
		},
		remove(el) {
			if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1);
		},
		parentNode: (el) => el.parent,
		nextSibling: (el) => el.parent?.children[el.parent.children.indexOf(el) + 1],
		setText(el, text) { el.text = text; },
		setElementText(el, text) { el.text = text; },
		patchProp() {},
	});

	const stub = { render() { return null; } };
	const passthroughStub = {
		render() { return this.$slots.default ? this.$slots.default() : null; },
	};

	function compileSfc(relPath, mocks) {
		const filename = path.basename(relPath);
		const source = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const id = `s188b4_${relPath.replace(/[^a-zA-Z0-9]/g, '_')}`;
		const { descriptor } = parse(source, { filename });
		const script = compileScript(descriptor, { id });
		const tpl = compileTemplate({
			source: descriptor.template.content,
			filename,
			id,
			compilerOptions: { bindingMetadata: script.bindings },
		});
		assert.deepEqual(tpl.errors, [], `${relPath} template must compile cleanly`);
		const evaluate = (code) => {
			const out = {};
			const js = ts.transpile(code, {
				target: ts.ScriptTarget.ES2021,
				module: ts.ModuleKind.CommonJS,
				esModuleInterop: true,
			});
			new Function('exports', 'require', js)(out, (reqId) => {
				if (reqId in mocks) return mocks[reqId];
				if (reqId.endsWith('.vue')) return stub;
				throw new Error(`Unexpected import in S18.8-04 SFC test (${relPath}): ${reqId}`);
			});
			return out;
		};
		return { ...evaluate(script.content).default, render: evaluate(tpl.code).render };
	}

	function mountComp(comp, props = {}) {
		const app = renderer.createApp({ render: () => vue.h(comp, props) });
		app.directive('loading', {});
		for (const tag of [
			'el-tabs', 'el-tab-pane', 'el-dialog', 'el-drawer', 'el-form', 'el-form-item',
			'el-row', 'el-col', 'el-card', 'el-alert', 'el-tooltip',
		]) {
			app.component(tag, passthroughStub);
		}
		app.component('el-table', stub);
		app.component('el-table-column', stub);
		app.config.errorHandler = (err) => { throw err; };
		app.config.warnHandler = () => {};
		const root = app.mount({ children: [] });
		return { app, root };
	}

	// 1) Enrichments (enrichments/index.vue + EnrichmentTagRulesTab + EnrichmentSourcesTab):
	//    WS switch isolates late tagRules/sources/entries, closes drawer/dialogs, propagates cross-tab conflict keys, and isolates same-WS rule save
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_configure: true },
			fetchPermissions: async () => {},
		});
		let releaseWs1Rules;
		let releaseWs1Sources;
		let releaseWs1Entries;
		let releaseSlowRuleSave;
		const toasts = { success: [], warning: [] };
		const mocks = {
			vue,
			'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({ push() {}, replace() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': {
				ElMessage: {
					success: (m) => toasts.success.push(m),
					warning: (m) => toasts.warning.push(m),
					error() {},
				},
				ElMessageBox: { confirm: async () => true },
			},
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/api/bubusentry/enrichment': {
				enrichmentApi: {
					listTagRules: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Rules = r));
						return {
							results: [{ id: ws * 10, name: `R-${ws}`, priority: 10, is_active: true, matchers: [], add_labels: { [`rule_key_${ws}`]: '1' }, remove_keys: [] }],
							count: 1,
						};
					},
					listSources: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Sources = r));
						return {
							results: [{ id: ws * 20, name: `S-${ws}`, source_type: 'static_table', priority: 10, is_active: true, config: { response_mappings: { [`src_key_${ws}`]: 'a' } } }],
							count: 1,
						};
					},
					listEntries: async (sourceId) => {
						if (sourceId === 20) await new Promise((r) => (releaseWs1Entries = r));
						return { results: [{ id: sourceId * 10, lookup_key: `k-${sourceId}`, extra_labels: { owner: 'ops' } }], count: 1 };
					},
					createTagRule: async () => ({}),
					updateTagRule: async () => {
						await new Promise((r) => (releaseSlowRuleSave = r));
						return {};
					},
					removeTagRule: async () => ({}),
					createSource: async () => ({}),
					updateSource: async () => ({}),
					removeSource: async () => ({}),
					createEntry: async () => ({}),
					updateEntry: async () => ({}),
					removeEntry: async () => ({}),
					importCsv: async () => ({ created: 0, updated: 0 }),
				},
			},
		};
		mocks['./EnrichmentTagRulesTab.vue'] = compileSfc('web/src/views/bubusentry/enrichments/EnrichmentTagRulesTab.vue', mocks);
		mocks['./EnrichmentSourcesTab.vue'] = compileSfc('web/src/views/bubusentry/enrichments/EnrichmentSourcesTab.vue', mocks);
		const comp = compileSfc('web/src/views/bubusentry/enrichments/index.vue', mocks);
		const { app, root } = mountComp(comp);
		await tick();
		const st = root.$.subTree.component.setupState;
		const rulesSt = st.tagRulesTabRef.$.setupState;
		const srcSt = st.sourcesTabRef.$.setupState;

		// Open entries drawer in WS 1 while WS 1 fetches are pending
		const openEntriesWs1 = srcSt.openEntries({ id: 20, name: 'S-1', source_type: 'static_table' });
		assert.equal(srcSt.entriesDrawerVisible, true);

		// Switch to WS 2
		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(srcSt.entriesDrawerVisible, false, 'Workspace switch must close entries drawer');
		assert.equal(rulesSt.tagRules[0]?.name, 'R-2');
		assert.equal(srcSt.sources[0]?.name, 'S-2');
		assert.deepEqual(st.tagRuleLabelKeys, ['rule_key_2']);
		assert.deepEqual(st.sourceLabelKeys, ['src_key_2']);

		// Release delayed WS 1 loads
		releaseWs1Rules();
		releaseWs1Sources();
		releaseWs1Entries();
		await openEntriesWs1;
		await tick();
		assert.equal(rulesSt.tagRules[0]?.name, 'R-2', 'Late WS 1 tagRules must NOT overwrite WS 2');
		assert.equal(srcSt.sources[0]?.name, 'S-2', 'Late WS 1 sources must NOT overwrite WS 2');
		assert.deepEqual(srcSt.entries, [], 'Late WS 1 entries must NOT pollute closed drawer');

		// Same-WS cancel -> reopen rule dialog while slow updateTagRule is in flight
		rulesSt.openEditTagRule(rulesSt.tagRules[0]);
		const slowRuleSave = rulesSt.submitTagRule();
		rulesSt.ruleDialogVisible = false;
		rulesSt.openCreateTagRule();
		rulesSt.ruleForm.name = 'FreshRuleDraft';
		const prevSuccessCount = toasts.success.length;
		releaseSlowRuleSave();
		await slowRuleSave;
		await tick();
		assert.equal(rulesSt.ruleDialogVisible, true, 'Stale rule save must NOT close reopened create draft');
		assert.equal(rulesSt.ruleForm.name, 'FreshRuleDraft');
		assert.equal(toasts.success.length, prevSuccessCount, 'Stale rule save must NOT pop success toast');

		// Switch to null -> clears everything & loading
		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(rulesSt.tagRules, []);
		assert.deepEqual(srcSt.sources, []);
		assert.equal(rulesSt.rulesLoading, false);
		assert.equal(srcSt.sourcesLoading, false);
		assert.equal(rulesSt.ruleDialogVisible, false);
		app.unmount();
	}

	// 2) Postmortems (postmortems/index.vue + PostmortemReportsTab + PostmortemActionsTab):
	//    WS switch isolates late list responses; WS -> null clears lists, summary, loading, and closes drawers/dialogs
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_configure: true, can_handle: true },
			fetchPermissions: async () => {},
		});
		const ws1PmResolvers = [];
		const ws1ActResolvers = [];
		let closedDrawer = 0;
		const openedPmIds = [];
		const mocks = {
			vue,
			'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({ push() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/constants/bubusentry': { SEVERITY_COLORS: { P0: '#f00' } },
			'/@/utils/bubusentryFormat': { formatDateTime: String },
			'/@/api/bubusentry/workspace': {
				workspaceApi: { listMembers: async () => ({ results: [] }), orgDirectory: async () => ({ users: [], teams: [], depts: [] }) },
			},
			'/@/api/bubusentry/insights': {
				insightApi: { getConfig: async () => ({ ai_configured: false, action_reminder_channel: null }) },
				postmortemApi: {
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => ws1PmResolvers.push(r));
						return { results: [{ id: ws * 10, title: `PM-${ws}`, severity: 'P1', status: 'draft', action_items_summary: { done: 0, total: 0, overdue: 0 } }], count: 1 };
					},
					remove: async () => ({}),
				},
				actionItemApi: {
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => ws1ActResolvers.push(r));
						return { results: [{ id: ws * 100, title: `AI-${ws}`, priority: 'P1', status: 'open' }], count: 1 };
					},
					summary: async () => ({ total: store.activeWorkspaceId, open: 1, in_progress: 0, done: 0, overdue: 0, mine_open: 0 }),
					update: async () => ({}),
					remove: async () => ({}),
				},
			},
		};
		const closable = {
			methods: {
				open(id) { openedPmIds.push(id); },
				close() { closedDrawer += 1; },
				closeAll() {},
				getEditingPmId: () => null,
			},
			render() { return null; },
		};
		mocks['./PostmortemEditorDrawer.vue'] = closable;
		mocks['./PostmortemActionDialogs.vue'] = closable;
		mocks['./PostmortemUtilityDialogs.vue'] = closable;
		mocks['./PostmortemReportsTab.vue'] = compileSfc('web/src/views/bubusentry/postmortems/PostmortemReportsTab.vue', mocks);
		mocks['./PostmortemActionsTab.vue'] = compileSfc('web/src/views/bubusentry/postmortems/PostmortemActionsTab.vue', mocks);
		const comp = compileSfc('web/src/views/bubusentry/postmortems/index.vue', mocks);
		const { app, root } = mountComp(comp);
		await tick();
		const st = root.$.subTree.component.setupState;
		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(st.postmortems[0]?.title, 'PM-2');
		assert.equal(st.actionItems[0]?.title, 'AI-2');
		assert.ok(closedDrawer >= 1);
		while (ws1PmResolvers.length) ws1PmResolvers.shift()();
		while (ws1ActResolvers.length) ws1ActResolvers.shift()();
		await tick();
		assert.equal(st.postmortems[0]?.title, 'PM-2', 'Late WS 1 postmortems must NOT overwrite WS 2');
		assert.equal(st.actionItems[0]?.title, 'AI-2', 'Late WS 1 actionItems must NOT overwrite WS 2');
		// Same horizontal guard as S188-05-R1: handleGenerated awaiting slow fetchPostmortems during WS switch must NOT open drawer in new WS
		store.activeWorkspaceId = 1;
		await tick();
		const pendingGen = st.handleGenerated(501);
		store.activeWorkspaceId = 2;
		await tick();
		while (ws1PmResolvers.length) ws1PmResolvers.shift()();
		while (ws1ActResolvers.length) ws1ActResolvers.shift()();
		await pendingGen;
		await tick();
		assert.deepEqual(openedPmIds, [], 'Stale handleGenerated after WS switch must NOT open WS 1 drawer in WS 2');
		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(st.postmortems, []);
		assert.deepEqual(st.actionItems, []);
		assert.equal(st.pmLoading, false);
		assert.equal(st.aiLoading, false);
		assert.equal(st.aiSummary.total, 0);
		app.unmount();
	}

	// 3) Inhibits (inhibits/index.vue + InhibitRulesTab + DropRulesTab):
	//    WS switch isolates late loads & totals; same-WS cancel->reopen isolates slow save; WS -> null clears loading & dialogs
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_configure: true },
			fetchPermissions: async () => {},
		});
		let releaseWs1Inh;
		let releaseWs1Drop;
		let releaseSlowInhSave;
		const toasts = { success: [] };
		const mocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': {
				ElMessage: { success: (m) => toasts.success.push(m), warning() {}, error() {} },
				ElMessageBox: { confirm: async () => true },
			},
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/api/bubusentry/alert': {
				inhibitApi: {
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Inh = r));
						return { results: [{ id: ws * 10, name: `INH-${ws}`, priority: 10, is_active: true, source_matchers: [], target_matchers: [], equal_labels: [] }], count: ws };
					},
					create: async () => ({}),
					update: async () => { await new Promise((r) => (releaseSlowInhSave = r)); return {}; },
					remove: async () => ({}),
				},
				dropRuleApi: {
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1Drop = r));
						return { results: [{ id: ws * 20, name: `DROP-${ws}`, priority: 10, is_active: true, matchers: [], dropped_count: 0 }], count: ws * 2 };
					},
					create: async () => ({}),
					update: async () => ({}),
					remove: async () => ({}),
				},
			},
		};
		mocks['vue-router'] = { useRoute: () => ({ path: '/bubusentry/inhibits', query: {} }), useRouter: () => ({ push() {}, replace() {} }) };
		mocks['/@/utils/ruleDraftPrefill'] = { consumeRuleDraftPrefill: () => null };
		mocks['./InhibitRulesTab.vue'] = compileSfc('web/src/views/bubusentry/inhibits/InhibitRulesTab.vue', mocks);
		mocks['./DropRulesTab.vue'] = compileSfc('web/src/views/bubusentry/inhibits/DropRulesTab.vue', mocks);
		const comp = compileSfc('web/src/views/bubusentry/inhibits/index.vue', mocks);
		const { app, root } = mountComp(comp);
		await tick();
		const st = root.$.subTree.component.setupState;
		const inhSt = st.inhibitTabRef.$.setupState;
		const dropSt = st.dropTabRef.$.setupState;

		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(inhSt.rules[0]?.name, 'INH-2');
		assert.equal(dropSt.dropRules[0]?.name, 'DROP-2');
		assert.equal(st.inhibitTotal, 2);
		assert.equal(st.dropTotal, 4);
		releaseWs1Inh();
		releaseWs1Drop();
		await tick();
		assert.equal(inhSt.rules[0]?.name, 'INH-2', 'Late WS 1 inhibit rules must NOT overwrite WS 2');
		assert.equal(dropSt.dropRules[0]?.name, 'DROP-2', 'Late WS 1 drop rules must NOT overwrite WS 2');

		// Same-WS cancel -> reopen inhibit dialog while slow update is in flight
		inhSt.openEdit(inhSt.rules[0]);
		const slowSave = inhSt.submitRule();
		inhSt.dialogVisible = false;
		inhSt.openCreate();
		inhSt.form.name = 'FreshInhibitDraft';
		const prevSuccess = toasts.success.length;
		releaseSlowInhSave();
		await slowSave;
		await tick();
		assert.equal(inhSt.dialogVisible, true, 'Stale inhibit save must NOT close reopened draft');
		assert.equal(inhSt.form.name, 'FreshInhibitDraft');
		assert.equal(toasts.success.length, prevSuccess);

		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(inhSt.rules, []);
		assert.deepEqual(dropSt.dropRules, []);
		assert.equal(inhSt.dialogVisible, false);
		assert.equal(inhSt.loading, false);
		assert.equal(dropSt.loading, false);
		app.unmount();
	}

	// 4) Identity (identity/index.vue + IdentityProvidersTab + IdentitySyncRunsTab):
	//    Rapid pagination/search isolates late earlier page response
	{
		let releasePage1;
		const mocks = {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/composables/useRouteTab': { useRouteTab: (v) => vue.ref(v) },
			'/@/utils/pluginI18n': {
				pluginName: (_fam, type, fb) => fb || type || '',
				pluginDescription: (_fam, _type, fb) => fb || '',
			},
			'/@/api/bubusentry/identity': {
				identityApi: {
					listPlugins: async () => ({ results: [] }),
					listSystemRoles: async () => ({ data: [] }),
					listProviders: async (params) => {
						if (params.page === 1) await new Promise((r) => (releasePage1 = r));
						return { results: [{ id: params.page, name: `IDP-P${params.page}`, is_active: true }], count: 2 };
					},
					listSyncRuns: async () => ({ results: [], count: 0 }),
					updateProvider: async () => ({}),
					deleteProvider: async () => ({}),
					testConnection: async () => ({ ok: true }),
					syncNow: async () => ({ status: 'succeeded', stats_json: {} }),
				},
			},
		};
		mocks['./IdentityProvidersTab.vue'] = compileSfc('web/src/views/bubusentry/identity/IdentityProvidersTab.vue', mocks);
		mocks['./IdentitySyncRunsTab.vue'] = compileSfc('web/src/views/bubusentry/identity/IdentitySyncRunsTab.vue', mocks);
		const comp = compileSfc('web/src/views/bubusentry/identity/index.vue', mocks);
		const { app, root } = mountComp(comp);
		await tick();
		const st = root.$.subTree.component.setupState;
		st.providersPage = 2;
		await st.fetchProviders();
		assert.equal(st.providers[0]?.name, 'IDP-P2');
		releasePage1();
		await tick();
		assert.equal(st.providers[0]?.name, 'IDP-P2', 'Late page 1 provider response must NOT overwrite page 2');
		app.unmount();
	}
}

async function testSprint188Batch5VueSfcSplitRegressions() {
	const { createRequire } = await import('node:module');
	const requireWeb = createRequire(new URL('../web/package.json', import.meta.url));
	const vue = requireWeb('vue');
	const { parse, compileScript, compileTemplate } = requireWeb('vue/compiler-sfc');
	const ts = requireWeb('typescript');
	const tick = () => new Promise((resolve) => setImmediate(resolve));

	const renderer = vue.createRenderer({
		createElement: (tag) => ({ tag, children: [] }),
		createText: (text) => ({ text }),
		createComment: () => ({}),
		insert(el, parent, anchor) {
			el.parent = parent;
			const i = parent.children.indexOf(anchor);
			parent.children.splice(i < 0 ? parent.children.length : i, 0, el);
		},
		remove(el) {
			if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1);
		},
		parentNode: (el) => el.parent,
		nextSibling: (el) => el.parent?.children[el.parent.children.indexOf(el) + 1],
		setText(el, text) { el.text = text; },
		setElementText(el, text) { el.text = text; },
		patchProp() {},
	});

	const stub = { render() { return null; } };
	const passthroughStub = {
		render() { return this.$slots.default ? this.$slots.default() : null; },
	};

	function compileSfc(relPath, mocks) {
		const filename = path.basename(relPath);
		const source = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const id = `s188b5_${relPath.replace(/[^a-zA-Z0-9]/g, '_')}`;
		const { descriptor } = parse(source, { filename });
		const script = compileScript(descriptor, { id });
		const tpl = compileTemplate({
			source: descriptor.template.content,
			filename,
			id,
			compilerOptions: { bindingMetadata: script.bindings },
		});
		assert.deepEqual(tpl.errors, [], `${relPath} template must compile cleanly`);
		const evaluate = (code) => {
			const out = {};
			const js = ts.transpile(code, {
				target: ts.ScriptTarget.ES2021,
				module: ts.ModuleKind.CommonJS,
				esModuleInterop: true,
			});
			new Function('exports', 'require', js)(out, (reqId) => {
				if (reqId in mocks) return mocks[reqId];
				if (reqId.endsWith('.vue')) return stub;
				throw new Error(`Unexpected import in S18.8-05 SFC test (${relPath}): ${reqId}`);
			});
			return out;
		};
		return { ...evaluate(script.content).default, render: evaluate(tpl.code).render };
	}

	function mountComp(comp, props = {}) {
		const app = renderer.createApp({ render: () => vue.h(comp, props) });
		app.directive('loading', {});
		for (const tag of [
			'el-dialog', 'el-form', 'el-form-item', 'el-row', 'el-col',
			'el-descriptions', 'el-descriptions-item',
		]) {
			app.component(tag, passthroughStub);
		}
		app.component('el-table', stub);
		app.component('el-table-column', stub);
		app.config.errorHandler = (err) => { throw err; };
		app.config.warnHandler = () => {};
		const root = app.mount({ children: [] });
		return { app, root };
	}

	// 1) Changes (changes/index.vue + ChangeFormDialog + ChangeWebhookSnippetDialog):
	//    WS switch isolates late list & closes dialogs; same-WS cancel->reopen isolates slow save; WS -> null clears loading
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			currentUser: { username: 'alice', name: 'Alice' },
			activeCapabilities: { can_handle: true, can_configure: true },
			fetchPermissions: async () => {},
		});
		let releaseWs1List;
		let releaseSlowUpdate;
		const toasts = { success: [] };
		const mocks = {
			vue,
			'vue-router': { useRouter: () => ({ push() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': {
				ElMessage: { success: (m) => toasts.success.push(m), warning() {}, error() {} },
				ElMessageBox: { confirm: async () => true },
			},
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/utils/baseUrl': { getBaseURL: () => '/' },
			'/@/utils/bubusentryFormat': { formatDateTime: String },
			'/@/api/bubusentry/insights': {
				changeEventApi: {
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => (releaseWs1List = r));
						return { results: [{ id: ws * 10, title: `CHG-${ws}`, change_type: 'deploy', status: 'succeeded' }], count: 1 };
					},
					create: async () => ({}),
					update: async () => { await new Promise((r) => (releaseSlowUpdate = r)); return {}; },
					remove: async () => ({}),
				},
			},
		};
		mocks['./ChangeFormDialog.vue'] = compileSfc('web/src/views/bubusentry/changes/ChangeFormDialog.vue', mocks);
		mocks['./ChangeWebhookSnippetDialog.vue'] = compileSfc('web/src/views/bubusentry/changes/ChangeWebhookSnippetDialog.vue', mocks);
		const comp = compileSfc('web/src/views/bubusentry/changes/index.vue', mocks);
		const { app, root } = mountComp(comp);
		await tick();
		const st = root.$.subTree.component.setupState;
		const formSt = st.formDialogRef.$.setupState;
		const snipSt = st.snippetDialogRef.$.setupState;
		formSt.openCreate();
		snipSt.open();
		assert.equal(formSt.visible, true);
		assert.equal(snipSt.visible, true);

		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(formSt.visible, false, 'Workspace switch must close ChangeFormDialog');
		assert.equal(snipSt.visible, false, 'Workspace switch must close ChangeWebhookSnippetDialog');
		assert.equal(st.rows[0]?.title, 'CHG-2');
		releaseWs1List();
		await tick();
		assert.equal(st.rows[0]?.title, 'CHG-2', 'Late WS 1 changes response must NOT overwrite WS 2');

		// Same-WS cancel -> reopen while slow update is in flight
		formSt.openEdit(st.rows[0]);
		const slowSave = formSt.submitForm();
		formSt.close();
		formSt.openCreate();
		formSt.form.title = 'FreshChangeDraft';
		const prevToast = toasts.success.length;
		releaseSlowUpdate();
		await slowSave;
		await tick();
		assert.equal(formSt.visible, true, 'Stale change save must NOT close reopened draft');
		assert.equal(formSt.form.title, 'FreshChangeDraft');
		assert.equal(toasts.success.length, prevToast);

		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(st.rows, []);
		assert.equal(st.loading, false);
		assert.equal(formSt.visible, false);
		app.unmount();
	}

	// 2) Heartbeats (heartbeats/index.vue + HeartbeatFormDialog + HeartbeatSnippetDialog):
	//    WS switch isolates late list; snippet token reveal isolates monitor A vs monitor B; stale create never hijacks reopened draft or opens snippet
	{
		const store = vue.reactive({
			loaded: true,
			activeWorkspaceId: 1,
			activeCapabilities: { can_handle: true, can_configure: true },
			fetchPermissions: async () => {},
		});
		const ws1ListResolvers = [];
		let releaseReveal10;
		let releaseSlowCreate;
		const toasts = { success: [] };
		const mocks = {
			vue,
			'vue-router': { useRouter: () => ({ push() {} }) },
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': {
				ElMessage: { success: (m) => toasts.success.push(m), warning() {}, error() {} },
				ElMessageBox: { confirm: async () => true },
			},
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/utils/bubusentryFormat': { formatDateTime: String },
			'/@/api/bubusentry/alert': {
				heartbeatApi: {
					list: async () => {
						const ws = store.activeWorkspaceId;
						if (ws === 1) await new Promise((r) => ws1ListResolvers.push(r));
						return {
							results: [{ id: ws * 10, name: `HB-${ws}`, status: 'alive', interval_seconds: 60, grace_seconds: 10, require_token: true, alert_severity: 'P1', is_active: true, ping_url: `/ping/${ws}` }],
							count: 1,
						};
					},
					create: async () => {
						await new Promise((r) => (releaseSlowCreate = r));
						return { id: 99, name: 'StaleHB', require_token: true, ping_url: '/ping/99', initial_token: 'tok-99' };
					},
					update: async () => ({}),
					remove: async () => ({}),
					revealToken: async (id) => {
						if (id === 10) await new Promise((r) => (releaseReveal10 = r));
						return { token: `SECRET-TOKEN-${id}` };
					},
					rotateToken: async (id) => ({ token: `ROT-${id}`, token_preview: '****' }),
					pingTest: async () => ({ recovered: false }),
					checkNow: async () => ({ checked: 1, fired: 0 }),
				},
			},
		};
		mocks['./HeartbeatFormDialog.vue'] = compileSfc('web/src/views/bubusentry/heartbeats/HeartbeatFormDialog.vue', mocks);
		mocks['./HeartbeatSnippetDialog.vue'] = compileSfc('web/src/views/bubusentry/heartbeats/HeartbeatSnippetDialog.vue', mocks);
		const comp = compileSfc('web/src/views/bubusentry/heartbeats/index.vue', mocks);
		const { app, root } = mountComp(comp);
		await tick();
		const st = root.$.subTree.component.setupState;
		const formSt = st.formDialogRef.$.setupState;
		const snipSt = st.snippetDialogRef.$.setupState;

		store.activeWorkspaceId = 2;
		await tick();
		await tick();
		assert.equal(st.items[0]?.name, 'HB-2');
		while (ws1ListResolvers.length) ws1ListResolvers.shift()();
		await tick();
		assert.equal(st.items[0]?.name, 'HB-2', 'Late WS 1 heartbeats list must NOT overwrite WS 2');

		// Monitor A slow token reveal -> close & open Monitor B -> Monitor A token MUST NOT leak into Monitor B!
		snipSt.open({ id: 10, name: 'MonA', require_token: true, ping_url: '/ping/10', token_preview: 'a***' });
		const slowRevealA = snipSt.handleRevealToken();
		snipSt.open({ id: 20, name: 'MonB', require_token: true, ping_url: '/ping/20', token_preview: 'b***' });
		assert.equal(snipSt.revealedToken, '');
		releaseReveal10();
		await slowRevealA;
		await tick();
		assert.equal(snipSt.revealedToken, '', 'Stale revealToken from Monitor A must NOT leak into Monitor B');
		snipSt.close();

		// Same-WS cancel -> reopen HeartbeatFormDialog while slow create is in flight -> must NOT close draft or open snippet
		formSt.openCreate();
		formSt.form.name = 'OldHB';
		const slowCreate = formSt.submitForm();
		formSt.close();
		formSt.openCreate();
		formSt.form.name = 'FreshHBDraft';
		const prevSuccess = toasts.success.length;
		releaseSlowCreate();
		await slowCreate;
		await tick();
		assert.equal(formSt.visible, true, 'Stale heartbeat create must NOT close reopened draft');
		assert.equal(formSt.form.name, 'FreshHBDraft');
		assert.equal(snipSt.visible, false, 'Stale heartbeat create must NOT hijack UI by opening snippet dialog');
		assert.equal(toasts.success.length, prevSuccess);

		// S188-05-R1: handleCreated awaiting slow fetchList(true) -> user switches WS 1 -> WS 2 -> old list completes ->
		// must NOT open WS 1 snippet or expose WS 1 initial_token in WS 2!
		store.activeWorkspaceId = 1;
		await tick();
		const ws1Created = {
			id: 77,
			workspace: 1,
			name: 'WS1-Mon',
			require_token: true,
			ping_url: '/ping/77',
			initial_token: 'SECRET-WS1-INITIAL',
		};
		const pendingHandleCreated = st.handleCreated(ws1Created);
		store.activeWorkspaceId = 2;
		await tick();
		while (ws1ListResolvers.length) ws1ListResolvers.shift()();
		await pendingHandleCreated;
		await tick();
		assert.equal(snipSt.visible, false, 'S188-05-R1: Workspace switch during handleCreated fetchList must NOT open WS 1 snippet in WS 2');
		assert.equal(snipSt.snippetTarget, null, 'S188-05-R1: Stale WS 1 monitor must be discarded');
		assert.equal(snipSt.revealedToken, '', 'S188-05-R1: Stale WS 1 initial_token must NOT leak into WS 2');

		// Normal same-workspace create still opens snippet with initial_token cleanly
		const ws2Created = {
			id: 88,
			workspace: 2,
			name: 'WS2-Mon',
			require_token: true,
			ping_url: '/ping/88',
			initial_token: 'SECRET-WS2-INITIAL',
		};
		await st.handleCreated(ws2Created);
		await tick();
		assert.equal(snipSt.visible, true, 'Normal same-workspace handleCreated must open snippet dialog');
		assert.equal(snipSt.snippetTarget?.id, 88);
		assert.equal(snipSt.revealedToken, 'SECRET-WS2-INITIAL');

		store.activeWorkspaceId = null;
		await tick();
		assert.deepEqual(st.items, []);
		assert.equal(st.loading, false);
		assert.equal(formSt.visible, false);
		assert.equal(snipSt.visible, false);
		app.unmount();
	}
}

// =========================================================================
// Test 20 (Sprint 18.8 Codex Review Regressions):
// S188-04-C1 / S188-02-C2: PostmortemEditorDrawer, ActionDialogs, UtilityDialogs
// S188-04-C2 / S188-01-C1: TagManagementTab workspace-null reset & TagRenameDialog canConfigure gating
// S188-05-C2: HeartbeatSnippetDialog same-monitor rotate supersedes pending reveal
// =========================================================================
async function testSprint188CodexReviewRegressions() {
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const vue = webReq('vue');
	const ts = webReq('typescript');
	const { parse, compileScript } = webReq('vue/compiler-sfc');
	const tick = async () => {
		await vue.nextTick();
		await new Promise((r) => setTimeout(r, 0));
		await vue.nextTick();
	};
	const pending = () => {
		let resolve;
		const promise = new Promise((r) => {
			resolve = r;
		});
		return { resolve, promise };
	};
	const compileSfc = (relPath, mocks) => {
		const absPath = path.join(repoRoot, relPath);
		const src = fs.readFileSync(absPath, 'utf8');
		const { descriptor } = parse(src, { filename: absPath });
		const compiled = compileScript(descriptor, { id: `codex-reg-${path.basename(relPath, '.vue')}` });
		const js = ts.transpile(compiled.content, {
			target: ts.ScriptTarget.ES2021,
			module: ts.ModuleKind.CommonJS,
		});
		const mod = { exports: {} };
		new Function('require', 'exports', 'module', js)(
			(id) => {
				if (id in mocks) return mocks[id];
				if (id.endsWith('.vue')) return { name: path.basename(id, '.vue'), render: () => null };
				throw new Error(`Unexpected import in ${relPath}: ${id}`);
			},
			mod.exports,
			mod
		);
		return mod.exports.default;
	};
	const mountComp = (comp, props = {}) => {
		const renderer = vue.createRenderer({
			createComment: () => ({}),
			insert() {},
			remove() {},
			parentNode: () => null,
			nextSibling: () => null,
		});
		const app = renderer.createApp({ ...comp, render: () => null }, props);
		const root = app.mount({});
		return { app, st: root.$.setupState };
	};

	// 1) PostmortemEditorDrawer: late save must not retarget report 2; blank title aborts publish; closed drawer drops late AI draft
	{
		const slowSave = pending();
		const slowAi = pending();
		const writes = [];
		const published = [];
		const comp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemEditorDrawer.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/utils/bubusentryFormat': { formatDateTime: String, formatDuration: String },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					get: async (id) => ({ id, title: `Report ${id}`, status: 'draft', severity: 'P1', owner: null, related_changes: [] }),
					update: async (id, row) => {
						writes.push([id, row.title]);
						if (writes.length === 1) await slowSave.promise;
						return { id, ...row };
					},
					publish: async (id) => {
						published.push(id);
						return { id, status: 'published' };
					},
					aiDraft: () => slowAi.promise,
				},
				actionItemApi: { list: async () => ({ results: [] }) },
			},
		});
		const { app, st } = mountComp(comp, {
			canHandle: true,
			aiConfigured: true,
			selectableUsers: [],
			rootCauseCategories: [],
			pmStatusMeta: {},
			actionStatusMeta: {},
			sevColor: {},
		});
		await st.open(1);
		st.pmForm.title = 'Edited 1';
		const firstSave = st.savePm();
		st.drawerVisible = false;
		await st.open(2);
		st.pmForm.title = 'Edited 2';
		slowSave.resolve();
		await firstSave;
		await st.savePm();
		assert.deepEqual(writes, [[1, 'Edited 1'], [2, 'Edited 2']], 'S188-04-C1: Late save must not retarget report 2');

		// Unmodified save sends zero PATCH; unmodified publish calls publish directly without PATCH
		const prevWrites = writes.length;
		await st.open(1);
		await st.savePm();
		assert.equal(writes.length, prevWrites, 'S188-02-C2: Unmodified save must emit zero PATCH');
		await st.publishPm();
		assert.equal(writes.length, prevWrites, 'S188-02-C2: Unmodified publish must skip PATCH and call publish directly');
		assert.deepEqual(published, [1]);
		published.length = 0;

		st.pmForm.title = '   ';
		await st.publishPm();
		assert.deepEqual(published, [], 'S188-02-C2: Blank title validation failure must abort publishPm');

		await st.open(1);
		const aiTask = st.runAiPostmortemDraft();
		st.close();
		await st.open(2);
		slowAi.resolve({ content: 'stale draft from pm1', model: 'stub' });
		await aiTask;
		assert.equal(st.pmForm.lessons_learned, '', 'S188-04-C1: Late AI draft from closed report must not append to next report');
		app.unmount();
	}

	// 1b) PostmortemEditorDrawer dirty-field PATCH: only sends modified fields, syncs baseline across consecutive saves
	{
		const payloads = [];
		const comp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemEditorDrawer.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/utils/bubusentryFormat': { formatDateTime: String, formatDuration: String },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					get: async () => ({
						id: 10,
						title: 'Initial',
						status: 'draft',
						severity: 'P1',
						root_cause_category: 'network',
						owner: 3,
						impact_summary: 'old impact',
						trigger_and_detection: 'old detect',
						root_cause: 'old rc',
						resolution_steps: 'old steps',
						lessons_learned: 'old lessons',
						related_changes: [],
					}),
					update: async (_id, body) => {
						payloads.push(structuredClone(body));
						return {
							id: 10,
							title: body.title ?? 'Initial',
							status: body.status ?? 'published',
							severity: body.severity ?? 'P1',
							root_cause_category: body.root_cause_category ?? 'network',
							owner: 3,
							impact_summary: 'server impact',
							trigger_and_detection: 'old detect',
							root_cause: 'old rc',
							resolution_steps: 'old steps',
							lessons_learned: body.lessons_learned ?? 'old lessons',
							related_changes: [],
						};
					},
				},
				actionItemApi: { list: async () => ({ results: [] }) },
			},
		});
		const { app, st } = mountComp(comp, {
			canHandle: true,
			aiConfigured: false,
			selectableUsers: [],
			rootCauseCategories: [],
			pmStatusMeta: {},
			actionStatusMeta: {},
			sevColor: {},
		});
		await st.open(10);
		st.pmForm.title = 'Title B';
		await st.savePm();
		assert.deepEqual(payloads[0], { title: 'Title B' }, 'S188-02-C2: Title-only edit must omit untouched status and body fields');
		assert.equal(st.pmForm.status, 'published', 'S188-02-C2: Returned server status must sync into form and baseline');
		assert.equal(st.pmForm.impact_summary, 'server impact');

		// Second consecutive save modifying lessons_learned only sends lessons_learned (not title or status)
		st.pmForm.lessons_learned = 'New lesson';
		await st.savePm();
		assert.deepEqual(payloads[1], { lessons_learned: 'New lesson' }, 'S188-02-C2: Consecutive save diffs against updated baseline');

		// Explicit status change sends status
		st.pmForm.status = 'in_review';
		await st.savePm();
		assert.deepEqual(payloads[2], { status: 'in_review' }, 'S188-02-C2: Explicit status edit is preserved');
		app.unmount();
	}

	// 1c) S188-04-C4: Mid-request typing survives save, publish (BOTH PATCH & POST phases), and delayed publish never regresses newer save baseline
	for (const phase of ['save', 'publish_patch', 'publish_post']) {
		const pmData = { id: 11, title: 'A', status: 'draft', severity: 'P1', lessons_learned: 'Original', related_changes: [] };
		const started = pending();
		const release = pending();
		const patchPayloads = [];
		const comp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemEditorDrawer.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/utils/bubusentryFormat': { formatDateTime: String, formatDuration: String },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					get: async () => ({ ...pmData }),
					update: async (_id, data) => {
						patchPayloads.push(structuredClone(data));
						Object.assign(pmData, data);
						if ((phase === 'save' || phase === 'publish_patch') && patchPayloads.length === 1) {
							started.resolve();
							await release.promise;
						}
						return { ...pmData };
					},
					publish: async () => {
						if (phase === 'publish_post') {
							started.resolve();
							await release.promise;
						}
						pmData.status = 'published';
						return { ...pmData };
					},
				},
				actionItemApi: { list: async () => ({ results: [] }) },
			},
		});
		const { app, st } = mountComp(comp, {
			canHandle: true,
			aiConfigured: false,
			selectableUsers: [],
			rootCauseCategories: [],
			pmStatusMeta: {},
			actionStatusMeta: {},
			sevColor: {},
		});
		await st.open(11);
		st.pmForm.title = 'B';
		const opTask = phase === 'save' ? st.savePm() : st.publishPm();
		await started.promise;
		st.pmForm.lessons_learned = 'Edited during request';
		release.resolve();
		await opTask;
		assert.equal(st.pmForm.lessons_learned, 'Edited during request', `S188-04-C4 (${phase}): Mid-request typing must survive response`);
		await st.savePm();
		assert.deepEqual(patchPayloads, [{ title: 'B' }, { lessons_learned: 'Edited during request' }], `S188-04-C4 (${phase}): Exactly one incremental PATCH`);
		await st.savePm();
		assert.equal(patchPayloads.length, 2, `S188-04-C4 (${phase}): Subsequent unchanged save sends zero PATCH`);
		app.unmount();
	}

	// Delayed publish response must NOT regress baseline after a newer completed save
	{
		const pmData = { id: 22, title: 'A', status: 'draft', severity: 'P1', lessons_learned: 'Original', related_changes: [] };
		const started = pending();
		const release = pending();
		const patchPayloads = [];
		const comp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemEditorDrawer.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/utils/bubusentryFormat': { formatDateTime: String, formatDuration: String },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					get: async () => ({ ...pmData }),
					update: async (_id, data) => {
						patchPayloads.push(structuredClone(data));
						Object.assign(pmData, data);
						return { ...pmData };
					},
					publish: async () => {
						pmData.status = 'published';
						const snapshot = { ...pmData };
						started.resolve();
						await release.promise;
						return snapshot;
					},
				},
				actionItemApi: { list: async () => ({ results: [] }) },
			},
		});
		const { app, st } = mountComp(comp, {
			canHandle: true,
			aiConfigured: false,
			selectableUsers: [],
			rootCauseCategories: [],
			pmStatusMeta: {},
			actionStatusMeta: {},
			sevColor: {},
		});
		await st.open(22);
		const pubTask = st.publishPm();
		await started.promise;
		st.pmForm.lessons_learned = 'Saved after publication';
		await st.savePm();
		release.resolve();
		await pubTask;
		assert.equal(st.pmForm.lessons_learned, 'Saved after publication');
		pmData.lessons_learned = 'Newer edit from another tab';
		await st.savePm();
		assert.deepEqual(patchPayloads, [{ lessons_learned: 'Saved after publication' }], 'S188-04-C4: Delayed publish must not regress newer save baseline');
		assert.equal(pmData.lessons_learned, 'Newer edit from another tab');
		app.unmount();
	}

	// 1d) S188-04-C4: Publish + concurrent Save agrees with server regardless of server commit order (before-patch & after-patch)
	for (const commit of ['before-patch', 'after-patch']) {
		const pmData = { id: 11, incident: 2, title: 'Report', status: 'draft', severity: 'P1', lessons_learned: 'Old', related_changes: [] };
		const received = pending();
		const release = pending();
		const comp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemEditorDrawer.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/utils/bubusentryFormat': { formatDateTime: String, formatDuration: String },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					get: async () => ({ ...pmData }),
					update: async (_id, body) => {
						Object.assign(pmData, body);
						return { ...pmData };
					},
					publish: async () => {
						if (commit === 'before-patch') pmData.status = 'published';
						const body = { ...pmData };
						received.resolve();
						await release.promise;
						if (commit === 'after-patch') pmData.status = 'published';
						return commit === 'before-patch' ? body : { ...pmData };
					},
				},
				actionItemApi: { list: async () => ({ results: [] }) },
			},
		});
		const { app, st } = mountComp(comp, {
			canHandle: true,
			aiConfigured: false,
			selectableUsers: [],
			rootCauseCategories: [],
			pmStatusMeta: {},
			actionStatusMeta: {},
			sevColor: {},
		});
		await st.open(11);
		const pubTask = st.publishPm();
		await received.promise;
		st.pmForm.lessons_learned = 'New text';
		const saveTask = st.savePm();
		await tick();
		release.resolve();
		await Promise.all([pubTask, saveTask]);
		assert.equal(st.pmForm.lessons_learned, 'New text');
		assert.deepEqual([st.pmForm.status, st.editingPm.status], ['published', 'published'], `S188-04-C4 (${commit}): status must agree with server`);
		app.unmount();
	}

	// 1e) S188-04-C4: Refreshing generated sections preserves unrelated edits made before or during refresh
	for (const timing of ['before', 'during']) {
		const pmData = { id: 11, incident: 2, title: 'Report', status: 'draft', severity: 'P1', root_cause: 'Old rc', lessons_learned: 'Old', related_changes: [] };
		const received = pending();
		const release = pending();
		const patches = [];
		const comp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemEditorDrawer.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/utils/bubusentryFormat': { formatDateTime: String, formatDuration: String },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					get: async () => ({ ...pmData }),
					generate: async (_incId, _refresh, pmId) => {
						assert.equal(pmId, 11);
						received.resolve();
						await release.promise;
						pmData.root_cause = 'New generated section';
						return { ...pmData };
					},
					update: async (_id, body) => {
						patches.push(structuredClone(body));
						Object.assign(pmData, body);
						return { ...pmData };
					},
				},
				actionItemApi: { list: async () => ({ results: [] }) },
			},
		});
		const { app, st } = mountComp(comp, {
			canHandle: true,
			aiConfigured: false,
			selectableUsers: [],
			rootCauseCategories: [],
			pmStatusMeta: {},
			actionStatusMeta: {},
			sevColor: {},
		});
		await st.open(11);
		if (timing === 'before') st.pmForm.lessons_learned = 'Local text';
		const refTask = st.refreshDraftFromIncident();
		await received.promise;
		if (timing === 'during') st.pmForm.lessons_learned = 'Local text';
		release.resolve();
		await refTask;
		assert.equal(st.pmForm.root_cause, 'New generated section');
		assert.equal(st.pmForm.lessons_learned, 'Local text', `S188-04-C4 (refresh ${timing}): unrelated lessons_learned must survive`);
		await st.savePm();
		assert.deepEqual(patches, [{ lessons_learned: 'Local text' }]);
		await st.savePm();
		assert.equal(patches.length, 1, `S188-04-C4 (refresh ${timing}): second save sends zero PATCH`);
		app.unmount();
	}

	// 2) PostmortemActionDialogs & PostmortemUtilityDialogs: late suggestions / markdown preview invalidated on closeAll
	{
		const lateSuggest = pending();
		const writes = [];
		const actionComp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemActionDialogs.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
			'/@/stores/workspace': { useWorkspaceStore: () => ({ currentUser: null }) },
			'./postmortemUtils': { decodeAssigneeTarget: () => ({}), encodeAssigneeTarget: () => '' },
			'/@/api/bubusentry/insights': {
				postmortemApi: {
					suggestActions: (id) => (id === 1 ? lateSuggest.promise : Promise.resolve({ suggestions: [{ title: 'B' }] })),
					bulkCreateActions: async (id, rows) => {
						writes.push([id, rows[0].title]);
						return { created_count: rows.length };
					},
				},
				actionItemApi: {},
			},
		});
		const { app: aApp, st: aSt } = mountComp(actionComp, {
			canHandle: true,
			postmortems: [],
			editingPmId: null,
			selectableUsers: [],
			orgTeams: [],
			orgDepts: [],
			actionCategories: [],
		});
		const firstSuggest = aSt.openSuggestActions({ id: 1 });
		aSt.closeAll();
		await aSt.openSuggestActions({ id: 2 });
		lateSuggest.resolve({ suggestions: [{ title: 'A' }] });
		await firstSuggest;
		await aSt.confirmBulkCreateSuggested();
		assert.deepEqual(writes, [[2, 'B']], 'S188-04-C1: Late suggestions from report 1 must not overwrite report 2');
		aApp.unmount();

		const lateMd = pending();
		const utilComp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemUtilityDialogs.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
			'/@/api/bubusentry/insights': { postmortemApi: { exportMarkdown: () => lateMd.promise }, actionItemApi: {}, insightApi: {} },
			'/@/api/bubusentry/incident': {},
			'/@/api/bubusentry/oncall': {},
		});
		const { app: uApp, st: uSt } = mountComp(utilComp, { selectableUsers: [] });
		const firstMd = uSt.openMarkdownPreview(1);
		uSt.closeAll();
		lateMd.resolve({ filename: 'pm1.md', markdown: '# PM 1' });
		await firstMd;
		assert.deepEqual([uSt.mdDialogVisible, uSt.mdContent], [false, ''], 'S188-04-C1: closeAll must invalidate pending Markdown preview');
		uApp.unmount();

		// Reminder policy: pending / rejected / A->B->A late response / normal loaded
		for (const mode of ['pending', 'rejected', 'aba_late', 'loaded']) {
			let ws = 1;
			let scope = 0;
			let aCalls = 0;
			const slowA = pending();
			const slowB = pending();
			const policyWrites = [];
			const polComp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemUtilityDialogs.vue', {
				vue,
				'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
				'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
				'/@/api/bubusentry/insights': {
					postmortemApi: {},
					actionItemApi: {},
					insightApi: {
						getConfig: async () => {
							if (mode === 'aba_late' && ws === 1) {
								aCalls += 1;
								if (aCalls === 1) return slowA.promise;
								return { action_remind_before_days: 5, action_default_escalation_chain: [99] };
							}
							if (ws === 1) return { action_remind_before_days: 13, action_default_escalation_chain: [81] };
							if (mode === 'rejected') throw new Error('unavailable');
							if (mode === 'aba_late') return { action_remind_before_days: 2, action_default_escalation_chain: [77] };
							return slowB.promise;
						},
						updateConfig: async (data) => {
							policyWrites.push([ws, data.action_remind_before_days, [...data.action_default_escalation_chain]]);
						},
					},
				},
				'/@/api/bubusentry/incident': {},
				'/@/api/bubusentry/oncall': { notificationApi: { listChannels: async () => ({ results: [] }) } },
			});
			const { app: pApp, st: pSt } = mountComp(polComp, {
				selectableUsers: [],
				getWorkspaceId: () => ws,
				getWorkspaceScopeGen: () => scope,
			});

			if (mode === 'aba_late') {
				const staleA = pSt.openReminderPolicy();
				ws = 2;
				scope += 1;
				pSt.closeAll();
				ws = 1;
				scope += 1;
				await pSt.openReminderPolicy();
				slowA.resolve({ action_remind_before_days: 13, action_default_escalation_chain: [81] });
				await staleA;
				await tick();
				assert.equal(pSt.reminderPolicyForm.action_remind_before_days, 5, 'S188-04-C1: Late A1 config must not overwrite fresh A2 config');
				await pSt.saveReminderPolicy();
				assert.deepEqual(policyWrites, [[1, 5, [99]]]);
			} else {
				await pSt.openReminderPolicy();
				assert.equal(pSt.reminderPolicyForm.action_remind_before_days, 13);
				ws = 2;
				scope += 1;
				pSt.closeAll();
				const openB = pSt.openReminderPolicy().catch(() => {});
				if (mode === 'loaded') slowB.resolve({ action_remind_before_days: 3, action_default_escalation_chain: [82] });
				if (mode !== 'pending') await openB;
				await tick();
				assert.notEqual(pSt.reminderPolicyForm.action_remind_before_days, 13, `S188-04-C1 (${mode}): Stale WS A days must be cleared`);
				await pSt.saveReminderPolicy();
				if (mode === 'pending') {
					slowB.resolve({ action_remind_before_days: 3, action_default_escalation_chain: [82] });
					await openB;
				}
				assert.deepEqual(
					policyWrites,
					mode === 'loaded' ? [[2, 3, [82]]] : [],
					`S188-04-C1 (${mode}): Save gate mismatch`
				);
			}
			pApp.unmount();
		}

		// S188-04-C3: handleViewAuditLogs preserves channel across synchronous dialog close (initial + retry)
		for (const retry of [false, true]) {
			const jumped = [];
			let shouldFail = retry;
			const auditComp = compileSfc('web/src/views/bubusentry/postmortems/PostmortemUtilityDialogs.vue', {
				vue,
				'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
				'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
				'/@/api/bubusentry/insights': {
					postmortemApi: {},
					actionItemApi: {},
					insightApi: { getConfig: async () => ({ action_reminder_channel: 37 }) },
				},
				'/@/api/bubusentry/incident': {},
				'/@/api/bubusentry/oncall': {
					notificationApi: {
						listChannels: async () => {
							if (shouldFail) throw new Error('channels unavailable');
							return { results: [{ id: 37 }] };
						},
					},
				},
			});
			const { app: jApp, st: jSt } = mountComp(auditComp, {
				selectableUsers: [],
				getWorkspaceId: () => 1,
				getWorkspaceScopeGen: () => 2,
				onJumpReminderLogs: (id) => jumped.push(id),
			});
			if (retry) {
				await jSt.openReminderPolicy();
				assert.equal(jSt.reminderPolicyForm.action_reminder_channel, null);
				shouldFail = false;
			}
			await jSt.openReminderPolicy();
			assert.equal(jSt.reminderPolicyForm.action_reminder_channel, 37);
			jSt.handleViewAuditLogs();
			assert.equal(jSt.policyDialogVisible, false);
			assert.equal(jSt.reminderPolicyForm.action_reminder_channel, null);
			assert.deepEqual(jumped, [37], `S188-04-C3 (retry=${retry}): jump-reminder-logs must emit captured channel 37`);
			jApp.unmount();
		}
	}

	// 3) TagManagementTab & TagRenameDialog: workspace null clears catalog/draft/loading; canConfigure gates rule strategy
	{
		const store = vue.reactive({ activeWorkspaceId: 1, activeCapabilities: { can_handle: true, can_configure: true } });
		const lateCatalog = pending();
		const tagComp = compileSfc('web/src/views/bubusentry/enrichments/TagManagementTab.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/stores/workspace': { useWorkspaceStore: () => store },
			'/@/api/bubusentry/enrichment': { enrichmentApi: { listTagCatalog: () => lateCatalog.promise } },
		});
		const { app, st } = mountComp(tagComp);
		st.openCreateTag();
		store.activeWorkspaceId = null;
		await tick();
		lateCatalog.resolve({ results: [{ id: 1 }], count: 1 });
		await tick();
		assert.deepEqual([st.items.length, st.editDialogVisible, st.loading], [0, false, false], 'S188-04-C2: Workspace null must clear TagManagementTab');
		app.unmount();

		const renamePayloads = [];
		const renameComp = compileSfc('web/src/views/bubusentry/enrichments/TagRenameDialog.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
			'/@/api/bubusentry/enrichment': {
				enrichmentApi: {
					renameTag: async (payload) => {
						renamePayloads.push(payload);
						return { updated_alert_count: 1, alert_ids: [1], definition_id: null, mapping_rule_id: payload.create_mapping_rule ? 9 : null };
					},
				},
			},
		});
		const { app: mApp, st: mSt } = mountComp(renameComp, { canConfigure: false });
		mSt.open({ label_key: 'env', label_value: 'staging' });
		mSt.renameForm.new_value = 'stage';
		mSt.renameForm.create_mapping_rule = true;
		await mSt.submitRenameTag();
		assert.equal(renamePayloads[0].create_mapping_rule, false, 'S188-01-C1: Non-admin TagRenameDialog must force create_mapping_rule=false');
		mApp.unmount();

		const { app: aApp, st: aSt } = mountComp(renameComp, { canConfigure: true });
		aSt.open({ label_key: 'env', label_value: 'staging' });
		aSt.renameForm.new_value = 'stage';
		aSt.renameForm.create_mapping_rule = true;
		aSt.renameForm.mapping_rule_priority = 15;
		aSt.renameForm.mapping_rule_overwrite = false;
		aSt.renameForm.mapping_rule_is_active = false;
		aSt.renameForm.mapping_rule_stop_on_match = true;
		await aSt.submitRenameTag();
		assert.equal(renamePayloads[1].create_mapping_rule, true);
		assert.equal(renamePayloads[1].mapping_rule_priority, 15);
		assert.equal(renamePayloads[1].mapping_rule_overwrite, false);
		assert.equal(renamePayloads[1].mapping_rule_is_active, false);
		assert.equal(renamePayloads[1].mapping_rule_stop_on_match, true);
		aApp.unmount();
	}

	// 4) HeartbeatSnippetDialog: same-monitor token rotation supersedes pending reveal
	{
		const lateReveal = pending();
		const snipComp = compileSfc('web/src/views/bubusentry/heartbeats/HeartbeatSnippetDialog.vue', {
			vue,
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { success() {}, warning() {}, error() {} }, ElMessageBox: { confirm: async () => true } },
			'/@/api/bubusentry/alert': {
				heartbeatApi: {
					revealToken: () => lateReveal.promise,
					rotateToken: async () => ({ token: 'rotated-tok', token_preview: '****' }),
				},
			},
		});
		const { app, st } = mountComp(snipComp, {
			canConfigure: true,
			getWorkspaceId: () => 1,
			getWorkspaceScopeGen: () => 1,
		});
		st.open({ id: 10, workspace: 1, require_token: true, ping_url: 'https://example.invalid/' });
		const pendingReveal = st.handleRevealToken();
		await st.handleRotateToken();
		assert.equal(st.revealedToken, 'rotated-tok');
		lateReveal.resolve({ token: 'old-tok' });
		await pendingReveal;
		assert.equal(st.revealedToken, 'rotated-tok', 'S188-05-C2: Pending reveal must not overwrite rotated token');
		assert.ok(st.curlCommand.includes('rotated-tok'));
		app.unmount();
	}
}

async function testHomeResponderWorkbenchAndRouting() {
	// 1. Verify home/{zh-cn,en}.ts key parity, interpolation parity, and zero hardcoded Chinese in all 5 Home SFCs
	const loadObj = (relPath) => {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const js = transpileTs(raw.replace(/\bexport\s+default\s+/, 'return '));
		return new Function(js)();
	};
	const flattenKeys = (obj, prefix = '', out = {}) => {
		for (const [k, v] of Object.entries(obj || {})) {
			const next = prefix ? `${prefix}.${k}` : k;
			if (v && typeof v === 'object' && !Array.isArray(v)) flattenKeys(v, next, out);
			else out[next] = String(v ?? '');
		}
		return out;
	};
	const zhFlat = flattenKeys(loadObj('web/src/i18n/pages/bubusentry/home/zh-cn.ts'));
	const enFlat = flattenKeys(loadObj('web/src/i18n/pages/bubusentry/home/en.ts'));
	assert.deepEqual(Object.keys(zhFlat).sort(), Object.keys(enFlat).sort(), 'home zh-cn/en i18n keys must match 100%');
	for (const key of Object.keys(zhFlat)) {
		const zhVars = [...zhFlat[key].matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		const enVars = [...enFlat[key].matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		assert.deepEqual(zhVars, enVars, `home i18n interpolation mismatch for ${key}`);
	}

	const homeFiles = [
		'web/src/views/bubusentry/home/index.vue',
		'web/src/views/bubusentry/home/HomeSetupChecklist.vue',
		'web/src/views/bubusentry/home/HomeKpiStrip.vue',
		'web/src/views/bubusentry/home/HomeMyIncidentsCard.vue',
		'web/src/views/bubusentry/home/HomeMyOnCallCard.vue',
	];
	let combinedHomeSrc = '';
	for (const rel of homeFiles) {
		const src = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		combinedHomeSrc += '\n' + src;
		const stripped = src.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\/[^\n]*/g, '').replace(/\/\*[\s\S]*?\*\//g, '');
		assert.equal(/[\u4e00-\u9fff]/.test(stripped), false, `${rel} must not contain hardcoded Chinese text`);
		assert.equal(/\bisEn\s*\?/.test(src), false, `${rel} must not use isEn ternary`);
	}
	for (const key of Object.keys(zhFlat)) {
		assert.equal(combinedHomeSrc.includes(`message.${key}`), true, `Unused home i18n key: message.${key}`);
	}

	// 2. Mount real Home SFCs in memory to verify workspaceScopeGen race guard, null reset, RBAC, and checklist auto-hide
	const vue = require('vue');
	const { parse: parseSfc, compileScript } = require('@vue/compiler-sfc');
	const defer = () => {
		let resolve, reject;
		const promise = new Promise((res, rej) => {
			resolve = res;
			reject = rej;
		});
		return { promise, resolve, reject };
	};
	const compileSfc = (relPath, mockMap) => {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const { descriptor } = parseSfc(raw, { filename: relPath });
		const compiled = compileScript(descriptor, { id: relPath.replace(/[^a-zA-Z0-9]/g, '_') });
		const transformed = esbuild.transformSync(compiled.content, {
			loader: 'ts',
			format: 'cjs',
			target: 'es2020',
		}).code;
		const mod = { exports: {} };
		const req = (spec) => {
			if (spec in mockMap) return mockMap[spec];
			throw new Error(`Unexpected import ${spec} in ${relPath}`);
		};
		new Function('exports', 'require', 'module', transformed)(mod.exports, req, mod);
		const comp = mod.exports.default;
		comp.render = () => vue.h('div');
		return comp;
	};
	const mountComp = (comp, propsData = {}) => {
		const noop = () => {};
		const renderer = vue.createRenderer({
			patchProp: noop,
			insert: noop,
			remove: noop,
			createElement: (tag) => ({ tag }),
			createText: (t) => ({ t }),
			createComment: (t) => ({ t }),
			setText: noop,
			setElementText: noop,
			parentNode: () => null,
			nextSibling: () => null,
		});
		const exposed = {};
		const wrapper = vue.defineComponent({
			setup() {
				const childRef = vue.ref(null);
				vue.onMounted(() => {
					Object.assign(exposed, childRef.value || {});
				});
				return () => vue.h(comp, { ...propsData, ref: childRef });
			},
		});
		const app = renderer.createApp(wrapper);
		app.mount({ tag: 'root' });
		return { app, st: app._instance.subTree.component.setupState, exposed };
	};

	const wsState = vue.reactive({
		activeWorkspaceId: 1,
		activeCapabilities: { can_configure: false, can_handle: false },
	});
	const ackCalls = [];
	const pushedRoutes = [];
	let ws1Summary = defer();
	let ws2Summary = defer();
	let ws1List = defer();
	let ws2List = defer();

	const iconsProxy = new Proxy({}, { get: () => vue.defineComponent({ render: () => vue.h('span') }) });
	const stubChild = vue.defineComponent({ render: () => vue.h('div') });
	const homeComp = compileSfc('web/src/views/bubusentry/home/index.vue', {
		vue,
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'vue-router': { useRouter: () => ({ push: (r) => pushedRoutes.push(r) }) },
		'element-plus': { ElMessage: { success() {}, warning() {}, error() {} } },
		'@element-plus/icons-vue': iconsProxy,
		'/@/stores/workspace': { useWorkspaceStore: () => wsState },
		'/@/utils/configHealthI18n': { configHealthCheckLabel: (_t, k) => k },
		'/@/api/bubusentry/incident': {
			incidentApi: {
				mySummary: () => (wsState.activeWorkspaceId === 1 ? ws1Summary.promise : ws2Summary.promise),
				list: () => (wsState.activeWorkspaceId === 1 ? ws1List.promise : ws2List.promise),
				ack: async (id) => {
					ackCalls.push(id);
					return {};
				},
			},
			routingApi: { list: async () => ({ count: wsState.activeWorkspaceId === 2 ? 1 : 0, results: [] }) },
		},
		'/@/api/bubusentry/alert': {
			alertApi: { labelFacets: async () => ({ summary: { total: 2, p0: 1, p1: 0, unhandled: 1 } }) },
		},
		'/@/api/bubusentry/integration': {
			integrationApi: { list: async () => ({ count: 1, results: [] }) },
		},
		'/@/api/bubusentry/insights': {
			actionItemApi: { summary: async () => ({ total: 2, open: 1, in_progress: 0, done: 1, overdue: 1, mine_open: 1 }) },
		},
		'/@/api/bubusentry/oncall': {
			notificationApi: { listChannels: async () => ({ count: 1, results: [] }) },
			oncallApi: {
				myShifts: async () => ({ user_id: 1, days: 7, active_now: [], summary: { active_schedule_count: 0, upcoming_shift_count: 0, primary_days: 0, backup_days: 0 }, shifts: [] }),
				listSchedules: async () => ({ count: 1, results: [] }),
			},
		},
		'/@/api/bubusentry/pipeline': {
			pipelineApi: {
				configHealth: async () => ({
					workspace_id: wsState.activeWorkspaceId,
					filtered_domain: null,
					checked_at: '2027-01-02T00:00:00Z',
					duration_ms: 5,
					healthy: true,
					summary: { critical: 0, warning: 0, total: 0, by_domain: {} },
					checks: {},
					issues: [],
				}),
			},
		},
		'./HomeConfigHealthCard.vue': stubChild,
		'./HomeKpiStrip.vue': stubChild,
		'./HomeMyIncidentsCard.vue': stubChild,
		'./HomeMyOnCallCard.vue': stubChild,
		'./HomeSetupChecklist.vue': stubChild,
	});

	const { app, st } = mountComp(homeComp);
	await vue.nextTick();
	assert.equal(st.loading, true, 'Home must enter loading state while WS 1 fetches');

	// Switch to WS 2 BEFORE WS 1 finishes
	wsState.activeWorkspaceId = 2;
	await vue.nextTick();
	ws2Summary.resolve({ mine_open: 2, mine_triggered: 1, mine_alert_count: 4, my_teams_open: 2, unclaimed_open: 0, all_open: 2, top_my_incidents: [] });
	ws2List.resolve({
		count: 1,
		results: [{ id: 202, incident_no: 'INC-WS2', title: 'WS2 outage', severity: 'P0', status: 'triggered', alert_count: 2, triggered_at: '2026-12-28T00:00:00Z', assignee_name: 'Alice' }],
	});
	await new Promise((r) => setTimeout(r, 20));
	assert.equal(st.mySummary?.mine_open, 2);
	assert.equal(st.incidentsList[0]?.incident_no, 'INC-WS2');
	assert.equal(st.setupCounts.routingRules, 1);

	// Late WS 1 responses resolve AFTER WS 2 -> MUST be ignored!
	ws1Summary.resolve({ mine_open: 99, mine_triggered: 99, mine_alert_count: 99, my_teams_open: 99, unclaimed_open: 99, all_open: 99, top_my_incidents: [] });
	ws1List.resolve({
		count: 1,
		results: [{ id: 101, incident_no: 'INC-WS1', title: 'Stale WS1', severity: 'P1', status: 'triggered', alert_count: 1, triggered_at: '2026-12-28T00:00:00Z', assignee_name: 'Bob' }],
	});
	await new Promise((r) => setTimeout(r, 20));
	assert.equal(st.mySummary?.mine_open, 2, 'Late WS1 summary must not overwrite WS2');
	assert.equal(st.incidentsList[0]?.incident_no, 'INC-WS2', 'Late WS1 incidents must not overwrite WS2');

	// VIEWER (can_handle=false) must NOT invoke incidentApi.ack
	await st.handleAckIncident(st.incidentsList[0]);
	assert.deepEqual(ackCalls, [], 'VIEWER must be blocked from acknowledging incidents on Home');

	// Workspace cleared to null -> immediate state clear + loading=false
	wsState.activeWorkspaceId = null;
	await vue.nextTick();
	assert.equal(st.mySummary, null);
	assert.deepEqual(st.incidentsList, []);
	assert.equal(st.loading, false);
	assert.equal(st.incidentsLoading, false);
	app.unmount();

	// 3. Checklist component auto-hides when all 4 steps are configured, and blocks navigation when canConfigure=false
	const checklistComp = compileSfc('web/src/views/bubusentry/home/HomeSetupChecklist.vue', {
		vue,
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'vue-router': { useRouter: () => ({ push: (r) => pushedRoutes.push(r) }) },
		'@element-plus/icons-vue': iconsProxy,
	});
	const { app: appIncomplete, st: stInc } = mountComp(checklistComp, {
		loaded: true,
		workspaceId: 2,
		canConfigure: false,
		counts: { integrations: 1, channels: 0, routingRules: 1, oncallSchedules: 0 },
	});
	assert.equal(stInc.visible, true, 'Incomplete checklist must be visible once loaded');
	assert.equal(stInc.completedCount, 2);
	stInc.navigateTo('/bubusentry/notifications');
	assert.deepEqual(pushedRoutes, [], 'Non-admin must not navigate via checklist configure button');
	appIncomplete.unmount();

	const { app: appComplete, st: stDone } = mountComp(checklistComp, {
		loaded: true,
		workspaceId: 2,
		canConfigure: true,
		counts: { integrations: 1, channels: 1, routingRules: 1, oncallSchedules: 1 },
	});
	assert.equal(stDone.allCompleted, true);
	assert.equal(stDone.visible, false, 'Checklist must auto-hide once all 4 steps are configured');
	appComplete.unmount();
}

async function testPluginMetadataBilingualI18nAndFallback() {
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const VueI18nPkg = webReq('vue-i18n');
	const { zh: mergedZh, en: mergedEn } = loadMergedBubuDicts();
	const realI18n = VueI18nPkg.createI18n({
		legacy: false,
		locale: 'zh-cn',
		fallbackLocale: 'zh-cn',
		silentTranslationWarn: true,
		missingWarn: false,
		silentFallbackWarn: true,
		fallbackWarn: false,
		messages: { 'zh-cn': { message: mergedZh }, en: { message: mergedEn } },
	});

	const pluginUtilRaw = fs
		.readFileSync(path.join(repoRoot, 'web/src/utils/pluginI18n.ts'), 'utf8')
		.replace(/^import[\s\S]*?;\s*$/gm, '')
		.replace(/\bexport\s+/g, '');
	const mod = new Function(
		'i18n',
		transpileTs(
			`${pluginUtilRaw}\nreturn { pluginName, pluginDescription, pluginBadge, pluginCallbackLabel, pluginFieldLabel, pluginFieldPlaceholder, pluginFieldHelp, pluginFieldOptionLabel, integrationCategoryLabel, integrationAuthModeLabel, integrationAuthModeDesc, imIdentityProviderLabel, imIdentityProviderShortLabel, imIdentityProviderPlaceholder, outboundEventLabel, outboundEventGroupLabel, apiKeyScopeLabel, apiKeyScopeDesc, apiKeyScopeGroupLabel, builtinAgentToolLabel, builtinAgentToolDesc };`
		)
	)(realI18n);

	// 1. Chinese locale returns localized built-in metadata
	realI18n.global.locale.value = 'zh-cn';
	assert.equal(mod.pluginName('integrations', 'zabbix', 'RAW'), 'Zabbix 监控');
	assert.equal(mod.integrationCategoryLabel('zabbix', 'RAW'), '基础设施监控');
	assert.equal(mod.integrationAuthModeLabel('none', 'RAW'), '无鉴权（仅限内网信任源）');
	assert.equal(mod.pluginName('notifications', 'wecom_aibot', 'RAW'), '企业微信智能机器人（长连接）');
	assert.equal(mod.pluginBadge('notifications', 'wecom_aibot', 'RAW'), '长连接双向交互');
	assert.equal(mod.pluginCallbackLabel('notifications', 'voice_call', 'RAW'), 'DTMF 回调 URL');
	assert.equal(mod.pluginFieldOptionLabel('notifications', 'wecom_aibot', 'chat_type', 2, 'RAW'), '群聊 (chat_type = 2)');
	assert.equal(mod.pluginFieldOptionLabel('identity', 'generic_http_directory', 'im_profile_field_override', '', 'RAW'), '不回填 IM 外部身份');
	assert.equal(mod.imIdentityProviderLabel('wecom', 'RAW'), '企业微信 UserID');
	assert.equal(mod.outboundEventLabel('incident.created', 'RAW'), '故障创建');
	assert.equal(mod.outboundEventGroupLabel('incident.created', 'RAW'), '故障生命周期');
	assert.equal(mod.apiKeyScopeLabel('alerts:read', 'RAW'), '告警只读');
	assert.equal(mod.builtinAgentToolLabel('query_related_alerts', 'RAW'), '查询同域关联告警');

	// 2. Switching locale to English immediately translates ALL 6 plugin families & catalog extras with zero CJK
	realI18n.global.locale.value = 'en';
	const enChecks = [
		mod.pluginName('integrations', 'zabbix', 'Zabbix 监控'),
		mod.pluginDescription('integrations', 'aliyun', '中文描述'),
		mod.integrationCategoryLabel('zabbix', '基础设施监控'),
		mod.integrationAuthModeLabel('none', '无鉴权'),
		mod.integrationAuthModeDesc('token_header', '中文说明'),
		mod.pluginName('notifications', 'wecom_aibot', '企微'),
		mod.pluginBadge('notifications', 'wecom_aibot', '长连接'),
		mod.pluginCallbackLabel('notifications', 'wecom_app', '企微回调 URL'),
		mod.pluginFieldLabel('notifications', 'wecom_aibot', 'chatid', '中文'),
		mod.pluginFieldPlaceholder('notifications', 'wecom_aibot', 'chatid', '中文'),
		mod.pluginFieldHelp('notifications', 'wecom_aibot', 'chatid', '中文'),
		mod.pluginFieldOptionLabel('notifications', 'wecom_aibot', 'chat_type', 2, '群聊'),
		mod.pluginName('aiops', 'openai_compatible', '中文'),
		mod.pluginName('cmdb', 'blueking_cmdb', '蓝鲸'),
		mod.pluginFieldOptionLabel('cmdb', 'netbox', 'sync_scope', 'both', '中文'),
		mod.pluginName('identity', 'wecom_directory', '企微'),
		mod.pluginFieldOptionLabel('identity', 'generic_http_directory', 'im_profile_field_override', '', '不回填'),
		mod.pluginName('openplatform', 'jira', 'Jira 工单同步'),
		mod.imIdentityProviderLabel('wecom', '企业微信 UserID'),
		mod.imIdentityProviderShortLabel('feishu', '飞书'),
		mod.imIdentityProviderPlaceholder('dingtalk', '中文'),
		mod.outboundEventLabel('incident.created', '故障创建'),
		mod.outboundEventGroupLabel('alert.created', '告警生命周期'),
		mod.apiKeyScopeLabel('config:write', '空间配置管理'),
		mod.apiKeyScopeGroupLabel('config:write', '配置治理'),
		mod.apiKeyScopeDesc('config:write', '中文描述'),
		mod.builtinAgentToolLabel('query_cmdb_asset', '查询 CMDB'),
		mod.builtinAgentToolDesc('query_cmdb_asset', '中文描述'),
	];
	for (const val of enChecks) {
		assert.ok(val && val.length > 0, 'Translated English metadata must be non-empty');
		assert.equal(/[\u4e00-\u9fff]/.test(val), false, `English plugin metadata must not contain CJK: ${val}`);
	}

	// 3. Third-party external plugin types safely fall back to backend-provided raw strings in both locales
	assert.equal(mod.pluginName('integrations', 'custom_siem_v2', 'Acme SIEM Adapter'), 'Acme SIEM Adapter');
	assert.equal(mod.pluginDescription('integrations', 'custom_siem_v2', 'Custom external plugin'), 'Custom external plugin');
	assert.equal(mod.pluginFieldLabel('notifications', 'custom_pager', 'routing_key', 'Routing Key'), 'Routing Key');
	assert.equal(mod.pluginFieldOptionLabel('notifications', 'custom_pager', 'mode', 'fast', 'Fast Mode'), 'Fast Mode');
	assert.equal(mod.integrationAuthModeLabel('custom_hmac_v3', 'Custom HMAC v3'), 'Custom HMAC v3');
	assert.equal(mod.imIdentityProviderLabel('slack', 'Slack Member ID'), 'Slack Member ID');
	assert.equal(mod.outboundEventLabel('custom.event', 'Custom Event'), 'Custom Event');
	assert.equal(mod.apiKeyScopeLabel('custom:read', 'Custom Read'), 'Custom Read');
	assert.equal(mod.builtinAgentToolLabel('custom_tool', 'Custom Tool'), 'Custom Tool');
}

async function testMultiResolutionResponsiveBaselineAndCollapsibleCatalog() {
	// 1. Static CSS & shell contract verification across the multi-resolution baseline
	const mainVue = fs.readFileSync(path.join(repoRoot, 'web/src/layout/component/main.vue'), 'utf8');
	assert.ok(mainVue.includes('bubu-main-container'), 'layout/component/main.vue must attach bubu-main-container');

	const modernScss = fs.readFileSync(path.join(repoRoot, 'web/src/theme/bubusentry-modern.scss'), 'utf8');
	assert.ok(modernScss.includes('container-name: bubu-main'), 'bubusentry-modern.scss must declare bubu-main container query');
	assert.ok(!modernScss.includes('--bubu-shell-max-width'), 'bubusentry-modern.scss must keep console pages full-width fluid (zero empty side gutters on 2560x1440)');
	assert.ok(modernScss.includes('.bubu-plugin-grid'), 'bubusentry-modern.scss must define .bubu-plugin-grid');
	assert.ok(modernScss.includes('@container bubu-main (max-width: 1360px)'), 'bubusentry-modern.scss must define compact 1366/1440/1512/1536 container tier');
	assert.ok(modernScss.includes('@supports not (container-type: inline-size)'), 'bubusentry-modern.scss must include @media fallback');

	const analyticsVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/analytics/index.vue'), 'utf8');
	assert.ok(analyticsVue.includes('new ResizeObserver'), 'analytics/index.vue must observe chart containers via ResizeObserver to prevent blank charts across display switches');
	assert.ok(analyticsVue.includes('onActivated('), 'analytics/index.vue must resize/re-render charts on KeepAlive activation');
	assert.ok(analyticsVue.includes('getDom() !== trendChartEl.value'), 'analytics/index.vue must dispose stale ECharts instances when tab DOM remounts');
	assert.ok(analyticsVue.includes('message.bubu.analytics.unassignedTeam'), 'analytics/index.vue must localize unassigned team rows via i18n');
	assert.ok(analyticsVue.includes('message.bubu.analytics.unclaimedResponder'), 'analytics/index.vue must localize unclaimed responder rows via i18n');

	const alertLogsVue = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertActionLogsTab.vue'), 'utf8');
	const logActionW = Number((alertLogsVue.match(/logsTable\.action'\)"\s+width="(\d+)"/) || [])[1] || 0);
	const logTimeW = Number((alertLogsVue.match(/logsTable\.time'\)"\s+width="(\d+)"/) || [])[1] || 0);
	assert.ok(logActionW >= 140, `AlertActionLogsTab action column must be >= 140px for English tags, got ${logActionW}`);
	assert.ok(logTimeW >= 170, `AlertActionLogsTab time column must be >= 170px for single-line timestamps, got ${logTimeW}`);

	const cardVue = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/PluginCatalogCard.vue'), 'utf8');
	assert.ok(cardVue.includes('-webkit-line-clamp: 2'), 'PluginCatalogCard must clamp descriptions to 2 lines');
	assert.ok(cardVue.includes('max-height: calc(2 * 1.5em)'), 'PluginCatalogCard must enforce explicit 2-line max-height so line 3 never leaks in flex cards');
	assert.ok(cardVue.includes(':title="props.description"'), 'PluginCatalogCard must expose full description via native tooltip');
	assert.ok(cardVue.includes('@container bubu-main (max-width: 1360px)'), 'PluginCatalogCard must adapt density for compact laptop containers (incl. MacBook Pro 14")');

	const catalogPages = [
		'web/src/views/bubusentry/integrations/IntegrationAdapterCatalog.vue',
		'web/src/views/bubusentry/notifications/NotificationChannelsTab.vue',
		'web/src/views/bubusentry/aiops/providers.vue',
		'web/src/views/bubusentry/aiops/AgentToolsTab.vue',
		'web/src/views/bubusentry/enrichments/CmdbSyncTab.vue',
		'web/src/views/bubusentry/identity/IdentityProvidersTab.vue',
		'web/src/views/bubusentry/openplatform/OpenplatformConnectorsTab.vue',
	];
	for (const rel of catalogPages) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		assert.ok(raw.includes('<CollapsibleCatalogSection'), `${rel} must use shared <CollapsibleCatalogSection>`);
		assert.ok(raw.includes('bubu-plugin-grid'), `${rel} must use shared .bubu-plugin-grid`);
	}

	for (const rel of ['web/src/views/bubusentry/home/index.vue', 'web/src/views/bubusentry/hub/index.vue']) {
		const raw = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		assert.ok(!raw.includes('bubu-page-contained'), `${rel} must remain full-width fluid without artificial side gutters`);
	}

	// 2. Real SFC behavior test of CollapsibleCatalogSection across 1366x768, 1536x864, 1440x900, 1920x1080, 2560x1440
	const webReq = createRequire(path.join(repoRoot, 'web/package.json'));
	const vue = webReq('vue');
	const { parse, compileScript, compileTemplate } = webReq('@vue/compiler-sfc');
	const esbuild = webReq('esbuild');

	const src = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/CollapsibleCatalogSection.vue'), 'utf8');
	const { descriptor } = parse(src, { filename: 'CollapsibleCatalogSection.vue' });
	const compiledScript = compileScript(descriptor, { id: 'bubu-catalog-test' });
	const compiledTpl = compileTemplate({
		source: descriptor.template.content,
		filename: 'CollapsibleCatalogSection.vue',
		id: 'bubu-catalog-test',
		compilerOptions: { bindingMetadata: compiledScript.bindings },
	});
	const scriptCjs = esbuild.transformSync(compiledScript.content, { loader: 'ts', format: 'cjs', target: 'es2020' }).code;
	const tplCjs = esbuild.transformSync(compiledTpl.code, { loader: 'ts', format: 'cjs', target: 'es2020' }).code;
	const compMod = { exports: {} };
	const tplMod = { exports: {} };
	const localReq = (id) => {
		if (id === 'vue') return vue;
		if (id === 'vue-i18n') return { useI18n: () => ({ t: (k) => k }) };
		throw new Error(`Unexpected import: ${id}`);
	};
	new Function('require', 'module', 'exports', scriptCjs)(localReq, compMod, compMod.exports);
	new Function('require', 'module', 'exports', tplCjs)(localReq, tplMod, tplMod.exports);
	const CatalogSectionComp = compMod.exports.default;
	CatalogSectionComp.render = tplMod.exports.render;

	const noopRenderer = vue.createRenderer({
		createElement: (tag) => ({ tag, props: {}, style: { display: '' }, children: [] }),
		createText: (text) => ({ text }),
		createComment: (text) => ({ comment: text }),
		insert: () => {},
		remove: () => {},
		patchProp: () => {},
		setText: () => {},
		setElementText: () => {},
		parentNode: () => null,
		nextSibling: () => null,
	});
	function mountCatalog(propsObj) {
		const propsRef = vue.reactive({ ...propsObj });
		let exposed = null;
		const Root = vue.defineComponent({
			setup() {
				const compRef = vue.ref(null);
				return () => vue.h(CatalogSectionComp, { ...propsRef, ref: (el) => { compRef.value = el; exposed = el; } });
			},
		});
		const app = noopRenderer.createApp(Root);
		app.config.warnHandler = () => {};
		app.mount({ tag: 'root', children: [] });
		return { app, propsRef, getExposed: () => exposed };
	}

	const origWindow = globalThis.window;
	const store = new Map();
	const mockStorage = {
		getItem: (k) => (store.has(k) ? store.get(k) : null),
		setItem: (k, v) => store.set(k, String(v)),
		removeItem: (k) => store.delete(k),
		clear: () => store.clear(),
	};

	try {
		// (a) Compact laptop (1536x864 / Windows 125%): empty workspace stays EXPANDED, configured collapses automatically
		globalThis.window = { innerWidth: 1536, innerHeight: 864, localStorage: mockStorage };
		store.clear();
		const m1 = mountCatalog({ title: 'Adapters', pluginCount: 8, configuredCount: 0, storageKey: 'test-int' });
		assert.equal(m1.getExposed().collapsed, false, 'Empty workspace on 1536x864 must stay expanded for onboarding');
		m1.propsRef.configuredCount = 3;
		await vue.nextTick();
		assert.equal(m1.getExposed().collapsed, true, 'Loaded configured instances on 1536x864 must auto-collapse catalog');
		m1.propsRef.configuredCount = 0;
		await vue.nextTick();
		assert.equal(m1.getExposed().collapsed, false, 'Switching back to empty workspace must re-expand catalog');
		m1.app.unmount();

		// (b) 1366x768, 1440x900, and MacBook Pro 14" (1512x982) with configuredCount > 0 start collapsed
		for (const [w, h] of [
			[1366, 768],
			[1440, 900],
			[1512, 982],
		]) {
			globalThis.window = { innerWidth: w, innerHeight: h, localStorage: mockStorage };
			store.clear();
			const mc = mountCatalog({ title: 'Channels', pluginCount: 11, configuredCount: 2, storageKey: `test-vp-${w}x${h}` });
			assert.equal(mc.getExposed().collapsed, true, `Viewport ${w}x${h} with existing items must start collapsed`);
			mc.app.unmount();
		}

		// (c) MacBook 16" (1728x1117), mainstream 1920x1080, and 2560x1440 stay expanded by default even when configuredCount > 0
		for (const [w, h] of [
			[1728, 1117],
			[1920, 1080],
			[2560, 1440],
		]) {
			globalThis.window = { innerWidth: w, innerHeight: h, localStorage: mockStorage };
			store.clear();
			const md = mountCatalog({ title: 'Channels', pluginCount: 11, configuredCount: 5, storageKey: `test-vp-${w}x${h}` });
			assert.equal(md.getExposed().collapsed, false, `Viewport ${w}x${h} must stay expanded by default`);
			// Explicit user toggle persists to localStorage and overrides auto behavior
			md.getExposed().toggle();
			assert.equal(md.getExposed().collapsed, true);
			assert.equal(store.get(`bubu_catalog_collapsed:test-vp-${w}x${h}`), '1');
			md.app.unmount();

			const mdReload = mountCatalog({ title: 'Channels', pluginCount: 11, configuredCount: 0, storageKey: `test-vp-${w}x${h}` });
			assert.equal(mdReload.getExposed().collapsed, true, 'Persisted user collapse preference must survive remount');
			mdReload.app.unmount();
		}
	} finally {
		if (origWindow === undefined) delete globalThis.window;
		else globalThis.window = origWindow;
	}
}

await testAlertsDetailFailureAndRace();
await testStatusPageDetailFailureAndStaleGuard();
await testSlaGovernanceGraceZeroPreserved();
await testUseAlertStreamSeqZeroAndOutOfOrder();
await testWorkflowReviewDetailRaceAndWorkspaceSwitch();
await testStatusPageScheduledUpdateAndToast();
await testUpgradeVersionCheckAndScopedRequest();
await testPluginMetadataDrivenNotificationsAndWarRoomUI();
await testSprint18EvidenceReportAndCitationGuard();
await testIntegrationsMetadataDrivenUIAndCreateSelection();
await testSprint181AppearanceLocaleAndTopbarControls();
await testSprint183CoreFlowModularI18nAndCopyGuard();
await testSprint185StageCDeclarativeRoutingAndReactiveGuards();
await testSprint185StageDNativeSystemPages();
await testSprint185StageEZeroFastCrudAndBubuAvatar();
await testFocusDrawerKeepAliveMultiLabelAndDeepLink();
await testSprint187WorkspaceScopeAndOnCallCalendarRegressions();
await testSprint188Batch3VueSfcSplitRegressions();
await testSprint188Batch4VueSfcSplitRegressions();
await testSprint188Batch5VueSfcSplitRegressions();
await testSprint188CodexReviewRegressions();
await testHomeResponderWorkbenchAndRouting();
await testPluginMetadataBilingualI18nAndFallback();
await testMultiResolutionResponsiveBaselineAndCollapsibleCatalog();

async function testSprint1907PolicyUiAndCardReceipts() {
	const imPolicyPath = path.join(repoRoot, 'web/src/views/bubusentry/workspaces/WorkspaceImCollabPolicyCard.vue');
	const wsPolicyPath = path.join(repoRoot, 'web/src/views/bubusentry/workspaces/WorkspacePolicyTab.vue');
	const receiptsPath = path.join(repoRoot, 'web/src/views/bubusentry/incidents/IncidentCardReceiptsPanel.vue');
	const warroomTabPath = path.join(repoRoot, 'web/src/views/bubusentry/incidents/IncidentWarroomTab.vue');

	const imPolicySrc = fs.readFileSync(imPolicyPath, 'utf8');
	const wsPolicySrc = fs.readFileSync(wsPolicyPath, 'utf8');
	const receiptsSrc = fs.readFileSync(receiptsPath, 'utf8');
	const warroomTabSrc = fs.readFileSync(warroomTabPath, 'utf8');

	// Modular line budgets (<= 800 lines) & Composition API <script setup lang="ts">
	assert.ok(imPolicySrc.split('\n').length <= 800, 'WorkspaceImCollabPolicyCard.vue must stay <= 800 lines');
	assert.ok(receiptsSrc.split('\n').length <= 800, 'IncidentCardReceiptsPanel.vue must stay <= 800 lines');
	assert.ok(imPolicySrc.includes('<script setup lang="ts">'), 'WorkspaceImCollabPolicyCard.vue must use script setup ts');
	assert.ok(receiptsSrc.includes('<script setup lang="ts">'), 'IncidentCardReceiptsPanel.vue must use script setup ts');

	// Wiring checks
	assert.ok(wsPolicySrc.includes('WorkspaceImCollabPolicyCard'), 'WorkspacePolicyTab must mount WorkspaceImCollabPolicyCard');
	assert.ok(wsPolicySrc.includes('imCollabRef.value?.fetchPolicy?.'), 'WorkspacePolicyTab must load IM collab policy with scopeGen');
	assert.ok(wsPolicySrc.includes('imCollabRef.value?.resetWorkspaceState'), 'WorkspacePolicyTab must reset IM collab policy on workspace switch');
	assert.ok(warroomTabSrc.includes('IncidentCardReceiptsPanel'), 'IncidentWarroomTab must mount IncidentCardReceiptsPanel');
	assert.ok(warroomTabSrc.includes('scheduled_archive_at'), 'IncidentWarroomTab must display scheduled_archive_at notice');

	// Pitfall 1 & Pitfall 4 invariants: scopeGen race guard, load-ready dual gate, baseline diff zero-PATCH guard
	assert.ok(imPolicySrc.includes('props.getScopeGen()'), 'WorkspaceImCollabPolicyCard must guard fetches with getScopeGen');
	assert.ok(imPolicySrc.includes('isLoadedForSelected'), 'WorkspaceImCollabPolicyCard must enforce load-ready dual gate');
	assert.ok(imPolicySrc.includes('baseline.value'), 'WorkspaceImCollabPolicyCard must diff against baseline snapshot');
	assert.ok(imPolicySrc.includes('imCollabNoChanges'), 'WorkspaceImCollabPolicyCard must skip PATCH on zero changes');

	// Rule 12: Zero hardcoded Chinese & zero isEn ternaries in both new SFCs
	for (const [label, src] of [
		['WorkspaceImCollabPolicyCard.vue', imPolicySrc],
		['IncidentCardReceiptsPanel.vue', receiptsSrc],
	]) {
		assert.ok(!/[\u4e00-\u9fff]/.test(src), `${label} must not contain hardcoded Chinese`);
		assert.ok(!/\bisEn\s*\?/.test(src), `${label} must not contain isEn ternary branches`);
	}

	// S19-R15, QA19-07 & P3 hardening guards: per-field diff PATCH, omit disabled empty prefix, 60s sync timeout, warning on all-failed sync
	assert.ok(
		imPolicySrc.includes('diffChangedFields') && imPolicySrc.includes('delete warroomPatch.resolved_name_prefix'),
		'WorkspaceImCollabPolicyCard must send per-field diff PATCH and omit empty resolved_name_prefix when rename_on_resolve is disabled'
	);
	const incApiSrc = fs.readFileSync(path.join(repoRoot, 'web/src/api/bubusentry/incident.ts'), 'utf8');
	assert.ok(
		incApiSrc.includes('/warroom/sync-cards/`, {}, { timeout: 60000 }'),
		'syncWarRoomCards must explicitly set 60000ms timeout'
	);
	const useWrSrc = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/incidents/useIncidentWarroom.ts'),
		'utf8'
	);
	assert.ok(
		useWrSrc.includes('(s.failed || 0) > 0 && (s.synced || 0) === 0') && useWrSrc.includes('ElMessage.warning'),
		'handleSyncWarRoomCards must show warning toast when all refreshed cards failed'
	);

	// QA19-07 behavioral verification: two admins modifying disjoint warroom fields preserve both edits
	const imScript = extractScriptSetup('web/src/views/bubusentry/workspaces/WorkspaceImCollabPolicyCard.vue');
	const imTranspiled = esbuild.transformSync(
		`${imScript}\nexport { fetchPolicy, savePolicy, warroomForm };`,
		{ loader: 'ts', format: 'cjs' }
	).code;
	const sharedPolicy = {
		workspace_id: 1,
		capabilities: { can_configure: true },
		im_card_policy: {},
		warroom_policy: { auto_archive_after_days: 0, auto_sync_members_on_escalate: true },
	};
	const sentPatches = [];
	const mockWsApi = {
		async getImCollabPolicy() {
			return structuredClone(sharedPolicy);
		},
		async updateImCollabPolicy(_id, patch) {
			sentPatches.push(patch);
			Object.assign(sharedPolicy.warroom_policy, patch.warroom_policy || {});
			return structuredClone(sharedPolicy);
		},
	};
	const mountImSession = () => {
		const mod = { exports: {} };
		const localMocks = {
			vue: require('vue'),
			'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
			'element-plus': { ElMessage: { info() {}, success() {}, warning() {} } },
			'/@/api/bubusentry/workspace': { workspaceApi: mockWsApi },
		};
		new Function('module', 'require', 'defineProps', 'defineExpose', imTranspiled)(
			mod,
			(k) => localMocks[k],
			() => ({ selectedId: 1, getScopeGen: () => 1 }),
			() => {}
		);
		return mod.exports;
	};
	const adminA = mountImSession();
	const adminB = mountImSession();
	await Promise.all([adminA.fetchPolicy(1), adminB.fetchPolicy(1)]);
	await adminB.savePolicy();
	assert.equal(sentPatches.length, 0, 'Unchanged policy must send zero PATCH requests');
	adminA.warroomForm.auto_archive_after_days = 7;
	await adminA.savePolicy();
	adminB.warroomForm.auto_sync_members_on_escalate = false;
	await adminB.savePolicy();
	assert.equal(sentPatches.length, 2);
	assert.equal(sharedPolicy.warroom_policy.auto_sync_members_on_escalate, false);
	assert.equal(sharedPolicy.warroom_policy.auto_archive_after_days, 7, 'Admin B PATCH must NOT overwrite Admin A field');
}

async function testSprint2001PipelineSimulatorDrawer() {
	const zhSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/simulator/zh-cn.ts'), 'utf8');
	const enSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/simulator/en.ts'), 'utf8');
	const loadTsObj = (src) => {
		const js = esbuild.transformSync(src, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('module', 'exports', js)(mod, mod.exports);
		return mod.exports.default;
	};
	const zhObj = loadTsObj(zhSrc).bubu.simulator;
	const enObj = loadTsObj(enSrc).bubu.simulator;
	const zhKeys = Object.keys(zhObj).sort();
	const enKeys = Object.keys(enObj).sort();
	assert.deepEqual(zhKeys, enKeys, 'simulator zh-cn and en i18n keys must match 100%');
	for (const k of zhKeys) {
		const zhVars = [...String(zhObj[k]).matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		const enVars = [...String(enObj[k]).matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		assert.deepEqual(zhVars, enVars, `simulator i18n interpolation vars mismatch on key: ${k}`);
		assert.equal(/[\u4e00-\u9fff]/.test(String(enObj[k])), false, `simulator en key ${k} must not contain Chinese`);
	}

	const drawerPath = path.join(repoRoot, 'web/src/components/bubusentry/PipelineSimulatorDrawer.vue');
	const resultPath = path.join(repoRoot, 'web/src/components/bubusentry/PipelineSimulatorResult.vue');
	const drawerSrc = fs.readFileSync(drawerPath, 'utf8');
	const resultSrc = fs.readFileSync(resultPath, 'utf8');
	for (const [label, src] of [['PipelineSimulatorDrawer.vue', drawerSrc], ['PipelineSimulatorResult.vue', resultSrc]]) {
		const stripped = src.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
		assert.equal(/[\u4e00-\u9fff]/.test(stripped), false, `${label} must have zero hardcoded Chinese`);
		assert.equal(/\bisEn\s*\?/.test(stripped), false, `${label} must not use isEn ? ternaries`);
		assert.equal(src.split('\n').length <= 800, true, `${label} must stay <= 800 lines`);
	}
	assert.equal(drawerSrc.includes("flush: 'sync'"), true, 'PipelineSimulatorDrawer must clean state synchronously on close');
	assert.equal(drawerSrc.includes('workspaceStore.activeWorkspaceId'), true, 'PipelineSimulatorDrawer must watch workspace switch');
	assert.equal(drawerSrc.includes('allowHttpEnrichment = ref(false)'), true, 'External HTTP enrichment probe must default to false');
	// S20-R01: API client MUST include /api/v1/ prefix (bubuClient baseURL does not include /api/v1)
	const pipelineApiSrc = fs.readFileSync(path.join(repoRoot, 'web/src/api/bubusentry/pipeline.ts'), 'utf8');
	assert.equal(
		pipelineApiSrc.includes("'/api/v1/pipeline/simulate/'"),
		true,
		'pipelineApi.simulate must call /api/v1/pipeline/simulate/'
	);
	// S20-R04: Drawer race guards, mode-switch reset, no duplicate ElMessage.error, and empty-events state
	assert.equal(drawerSrc.includes('myOpen !== openSeq'), true, 'openForAlert/openForIntegration must guard against close/switch races');
	assert.equal(drawerSrc.includes('watch(mode,'), true, 'Switching input mode must clear stale simResult');
	assert.equal(drawerSrc.includes('ElMessage.error'), false, 'Drawer must rely on bubuClient interceptor + inline alert instead of duplicate ElMessage.error');
	assert.equal(drawerSrc.includes('emptyEventsHint'), true, 'Drawer must distinguish 0 unpacked events from unrun state');
	assert.equal(resultSrc.includes('preview_channel_name'), true, 'Stage 6 card preview must show preview_channel_name');

	const routingSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/routing/index.vue'), 'utf8');
	const integSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/integrations/index.vue'), 'utf8');
	const alertsSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/index.vue'), 'utf8');
	assert.equal(routingSrc.includes('<PipelineSimulatorDrawer'), true, 'routing page must mount PipelineSimulatorDrawer');
	assert.equal(integSrc.includes('<PipelineSimulatorDrawer'), true, 'integrations page must mount PipelineSimulatorDrawer');
	assert.equal(alertsSrc.includes('<PipelineSimulatorDrawer'), true, 'alerts page must mount PipelineSimulatorDrawer');
}

async function testSprint2002ConfigHealthCheck() {
	const vue = require('vue');
	const { parse: parseSfc, compileScript } = require('@vue/compiler-sfc');
	const zhSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/configHealth/zh-cn.ts'), 'utf8');
	const enSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/configHealth/en.ts'), 'utf8');
	const loadTsObj = (src) => {
		const js = esbuild.transformSync(src, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('module', 'exports', js)(mod, mod.exports);
		return mod.exports.default;
	};
	const zhObj = loadTsObj(zhSrc).bubu.configHealth;
	const enObj = loadTsObj(enSrc).bubu.configHealth;
	const zhKeys = Object.keys(zhObj).sort();
	const enKeys = Object.keys(enObj).sort();
	assert.deepEqual(zhKeys, enKeys, 'configHealth zh-cn and en i18n keys must match 100%');
	for (const k of zhKeys) {
		const zhVars = [...String(zhObj[k]).matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		const enVars = [...String(enObj[k]).matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		assert.deepEqual(zhVars, enVars, `configHealth i18n interpolation vars mismatch on key: ${k}`);
		assert.equal(/[\u4e00-\u9fff]/.test(String(enObj[k])), false, `configHealth en key ${k} must not contain Chinese`);
	}

	const filesToAudit = [
		'web/src/views/bubusentry/home/HomeConfigHealthCard.vue',
		'web/src/components/bubusentry/ConfigHealthBanner.vue',
		'web/src/utils/configHealthI18n.ts',
	];
	for (const rel of filesToAudit) {
		const src = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const stripped = src.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
		assert.equal(/[\u4e00-\u9fff]/.test(stripped), false, `${rel} must have zero hardcoded Chinese`);
		assert.equal(/\bisEn\s*\?/.test(stripped), false, `${rel} must not use isEn ? ternaries`);
		assert.equal(src.split('\n').length <= 800, true, `${rel} must stay <= 800 lines`);
	}

	const pipelineApiSrc = fs.readFileSync(path.join(repoRoot, 'web/src/api/bubusentry/pipeline.ts'), 'utf8');
	assert.equal(
		pipelineApiSrc.includes("'/api/v1/pipeline/config-health/'"),
		true,
		'pipelineApi.configHealth must call /api/v1/pipeline/config-health/'
	);

	for (const rel of [
		'web/src/views/bubusentry/routing/index.vue',
		'web/src/views/bubusentry/oncall/index.vue',
		'web/src/views/bubusentry/notifications/index.vue',
		'web/src/views/bubusentry/integrations/index.vue',
	]) {
		const src = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		assert.equal(src.includes('<ConfigHealthBanner'), true, `${rel} must mount ConfigHealthBanner`);
	}

	// Behavioral mount tests for HomeConfigHealthCard & ConfigHealthBanner
	function compileSfcLocal(relPath, mocks) {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const { descriptor } = parseSfc(raw, { filename: relPath });
		const compiled = compileScript(descriptor, { id: relPath });
		const js = esbuild.transformSync(compiled.content, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		const customReq = (id) => {
			if (id in mocks) return mocks[id];
			throw new Error(`Unexpected import ${id} in ${relPath}`);
		};
		new Function('require', 'module', 'exports', js)(customReq, mod, mod.exports);
		const comp = mod.exports.default || mod.exports;
		comp.render = () => vue.h('div');
		return comp;
	}

	const iconsProxy = new Proxy({}, { get: () => vue.defineComponent({ render: () => vue.h('span') }) });
	const i18nModJs = esbuild.transformSync(
		fs.readFileSync(path.join(repoRoot, 'web/src/utils/configHealthI18n.ts'), 'utf8'),
		{ loader: 'ts', format: 'cjs' }
	).code;
	const i18nMod = { exports: {} };
	new Function('module', 'exports', i18nModJs)(i18nMod, i18nMod.exports);
	const i18nHelpers = i18nMod.exports;

	// S20-02-R02: identity_binding_missing action semantics per role & includes_current_user
	const identOtherIssue = {
		id: 'identity_binding_missing:notification_channel:9',
		check: 'identity',
		domain: 'notifications',
		severity: 'warning',
		code: 'identity_binding_missing',
		resource_type: 'notification_channel',
		resource_id: 9,
		resource_name: 'Feishu Prod',
		route_path: '/bubusentry/notifications',
		route_query: { tab: 'prefs' },
		details: { includes_current_user: false },
		message: '',
	};
	const identSelfIssue = {
		...identOtherIssue,
		details: { includes_current_user: true },
	};
	assert.equal(
		i18nHelpers.resolveConfigHealthAction(identOtherIssue, { canConfigure: true, isPlatformSuperuser: false }),
		null,
		'Workspace ADMIN must not be sent to own personal prefs when only teammates lack bindings'
	);
	assert.equal(
		i18nHelpers.resolveConfigHealthAction(identOtherIssue, { canConfigure: true, isPlatformSuperuser: true })?.path,
		'/system/identity',
		'Platform superuser should be routed to /system/identity for teammate identity sync'
	);
	const selfAct = i18nHelpers.resolveConfigHealthAction(identSelfIssue, { canConfigure: false, isPlatformSuperuser: false });
	assert.equal(selfAct?.path, '/bubusentry/notifications');
	assert.equal(selfAct?.query?.tab, 'prefs');
	assert.equal(selfAct?.labelKey, 'message.bubu.configHealth.bindSelfBtn');

	const pushedRoutes = [];
	const homeCardComp = compileSfcLocal('web/src/views/bubusentry/home/HomeConfigHealthCard.vue', {
		vue,
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'vue-router': { useRouter: () => ({ push: (r) => pushedRoutes.push(r) }) },
		'@element-plus/icons-vue': iconsProxy,
		'/@/utils/configHealthI18n': i18nHelpers,
	});

	const mountSimple = (comp, propsData) => {
		let exposed = null;
		const root = vue.defineComponent({
			setup() {
				const r = vue.ref(null);
				vue.onMounted(() => {
					exposed = r.value;
				});
				return () => vue.h(comp, { ref: r, ...propsData });
			},
		});
		const renderer = vue.createRenderer({
			patchProp() {},
			insert() {},
			remove() {},
			createElement: () => ({}),
			createText: () => ({}),
			createComment: () => ({}),
			setText() {},
			setElementText() {},
			parentNode: () => null,
			nextSibling: () => null,
		});
		const app = renderer.createApp(root);
		app.mount({});
		return { app, st: exposed };
	};

	// Option A: 0 issues -> HomeConfigHealthCard stays hidden (0px vertical footprint)
	const { app: appHealthy, st: stHealthy } = mountSimple(homeCardComp, {
		workspaceId: 1,
		canConfigure: true,
		health: {
			workspace_id: 1,
			filtered_domain: null,
			checked_at: '2027-01-02T00:00:00Z',
			duration_ms: 4,
			healthy: true,
			summary: { critical: 0, warning: 0, total: 0, by_domain: {} },
			checks: {},
			issues: [],
		},
	});
	assert.equal(stHealthy.visible, false, 'HomeConfigHealthCard must stay hidden when 0 issues');
	appHealthy.unmount();

	const sampleIssue = {
		id: 'routing_dead_channel:routing_rule:5',
		check: 'routing',
		domain: 'routing',
		severity: 'critical',
		code: 'routing_dead_channel',
		resource_type: 'routing_rule',
		resource_id: 5,
		resource_name: 'Rule A',
		route_path: '/bubusentry/routing',
		route_query: {},
		details: {},
		message: '',
	};

	// VIEWER (canConfigure=false) sees card but cannot navigate via fix button
	const { app: appViewer, st: stViewer } = mountSimple(homeCardComp, {
		workspaceId: 1,
		canConfigure: false,
		health: {
			workspace_id: 1,
			filtered_domain: null,
			checked_at: '2027-01-02T00:00:00Z',
			duration_ms: 4,
			healthy: false,
			summary: { critical: 1, warning: 0, total: 1, by_domain: {} },
			checks: {},
			issues: [sampleIssue],
		},
	});
	assert.equal(stViewer.visible, true, 'VIEWER must see config health findings');
	assert.equal(stViewer.expanded, true, 'Critical findings must default to expanded');
	stViewer.navigateToIssue(sampleIssue);
	assert.equal(pushedRoutes.length, 0, 'VIEWER must not navigate via fix action');
	appViewer.unmount();

	// ADMIN (canConfigure=true) navigates cleanly
	const { app: appAdmin, st: stAdmin } = mountSimple(homeCardComp, {
		workspaceId: 1,
		canConfigure: true,
		health: {
			workspace_id: 1,
			filtered_domain: null,
			checked_at: '2027-01-02T00:00:00Z',
			duration_ms: 4,
			healthy: false,
			summary: { critical: 1, warning: 0, total: 1, by_domain: {} },
			checks: {},
			issues: [sampleIssue],
		},
	});
	stAdmin.navigateToIssue(sampleIssue);
	assert.equal(pushedRoutes.length, 1);
	assert.equal(pushedRoutes[0].path, '/bubusentry/routing');
	appAdmin.unmount();

	// ConfigHealthBanner race-guard on workspace switch + 0-issue hidden + S20-02-R01 activeTab sync
	const wsState = vue.reactive({ activeWorkspaceId: 1, isPlatformSuperuser: false });
	const ws1Req = deferred();
	const ws2Req = deferred();
	const selectedTabs = [];
	const bannerComp = compileSfcLocal('web/src/components/bubusentry/ConfigHealthBanner.vue', {
		vue,
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'vue-router': {
			// Simulate stale route.query.tab='policies' while activeTab was switched back to 'schedules'
			useRoute: () => ({ path: '/bubusentry/oncall', query: { tab: 'policies' } }),
			useRouter: () => ({ push: (r) => pushedRoutes.push(r) }),
		},
		'@element-plus/icons-vue': iconsProxy,
		'/@/stores/workspace': { useWorkspaceStore: () => wsState },
		'/@/utils/configHealthI18n': { configHealthCheckLabel: (_t, k) => k },
		'/@/utils/configHealthI18n': i18nHelpers,
		'/@/api/bubusentry/pipeline': {
			pipelineApi: {
				configHealth: () => (wsState.activeWorkspaceId === 1 ? ws1Req.promise : ws2Req.promise),
			},
		},
	});
	const { app: appBanner, st: stBanner } = mountSimple(bannerComp, {
		domain: 'oncall',
		canConfigure: true,
		activeTab: 'schedules',
		onSelectTab: (tab) => selectedTabs.push(tab),
	});
	const schedIssue = {
		...sampleIssue,
		domain: 'oncall',
		code: 'oncall_coverage_gap',
		route_path: '/bubusentry/oncall',
		route_query: { tab: 'schedules' },
	};
	const policyIssue = {
		...sampleIssue,
		domain: 'oncall',
		code: 'escalation_no_steps',
		route_path: '/bubusentry/oncall',
		route_query: { tab: 'policies' },
	};
	assert.equal(
		stBanner.resolveVisibleAction(schedIssue),
		null,
		'S20-02-R01: Banner must hide jump button when activeTab already equals target tab even if route.query.tab is stale'
	);
	assert.ok(
		stBanner.resolveVisibleAction(policyIssue),
		'S20-02-R01: Banner must show jump button for policies when activeTab is schedules even if route.query.tab is policies'
	);
	const routesBeforeJump = pushedRoutes.length;
	stBanner.jumpToIssue(policyIssue);
	assert.equal(pushedRoutes.length, routesBeforeJump, 'Same-page tab switch must emit select-tab instead of no-op router.push');
	assert.deepEqual(selectedTabs, ['policies'], 'S20-02-R01: jumpToIssue must emit select-tab with target tab');

	wsState.activeWorkspaceId = 2;
	await vue.nextTick();
	ws2Req.resolve({
		workspace_id: 2,
		filtered_domain: 'oncall',
		checked_at: '2027-01-02T00:00:00Z',
		duration_ms: 3,
		healthy: true,
		summary: { critical: 0, warning: 0, total: 0, by_domain: {} },
		checks: {},
		issues: [],
	});
	await new Promise((r) => setTimeout(r, 15));
	assert.equal(stBanner.visible, false, 'Banner must stay hidden when WS2 has 0 issues');

	// Late WS1 critical response MUST be ignored
	ws1Req.resolve({
		workspace_id: 1,
		filtered_domain: 'oncall',
		checked_at: '2027-01-02T00:00:00Z',
		duration_ms: 3,
		healthy: false,
		summary: { critical: 1, warning: 0, total: 1, by_domain: {} },
		checks: {},
		issues: [sampleIssue],
	});
	await new Promise((r) => setTimeout(r, 15));
	assert.equal(stBanner.visible, false, 'Late WS1 response must not overwrite WS2 healthy state');
	appBanner.unmount();

	// S20-H03 & S20-H04: gateway heartbeat_timeout localized label + profile-updated banner refresh hook
	const zhDict = loadTsObj(zhSrc).bubu.configHealth;
	const enDict = loadTsObj(enSrc).bubu.configHealth;
	assert.equal(
		i18nHelpers.configHealthGatewayStatusLabel((k) => zhDict[k.split('.').pop()], 'heartbeat_timeout'),
		'心跳超时',
		'S20-H03: heartbeat_timeout must render localized Chinese label'
	);
	assert.equal(
		i18nHelpers.configHealthGatewayStatusLabel((k) => enDict[k.split('.').pop()], 'heartbeat_timeout'),
		'Heartbeat Timeout',
		'S20-H03: heartbeat_timeout must render localized English label'
	);
	const prefsTabSrc = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/notifications/NotificationPrefsTab.vue'),
		'utf8'
	);
	const notifIndexSrc = fs.readFileSync(
		path.join(repoRoot, 'web/src/views/bubusentry/notifications/index.vue'),
		'utf8'
	);
	assert.equal(prefsTabSrc.includes("emit('profile-updated')"), true, 'S20-H04: NotificationPrefsTab must emit profile-updated');
	assert.equal(notifIndexSrc.includes('@profile-updated='), true, 'S20-H04: notifications/index.vue must refresh health banner on profile-updated');
}

async function testSprint2003WorkbenchSpeedPolish() {
	const vue = require('vue');
	const { parse: parseSfc, compileScript } = require('@vue/compiler-sfc');
	const zhSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/workbench/zh-cn.ts'), 'utf8');
	const enSrc = fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/workbench/en.ts'), 'utf8');
	const loadTsObj = (src) => {
		const js = esbuild.transformSync(src, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('module', 'exports', js)(mod, mod.exports);
		return mod.exports.default;
	};
	const flatten = (obj, prefix = '') => {
		const out = {};
		for (const [k, v] of Object.entries(obj || {})) {
			const nk = prefix ? `${prefix}.${k}` : k;
			if (v && typeof v === 'object' && !Array.isArray(v)) Object.assign(out, flatten(v, nk));
			else out[nk] = String(v);
		}
		return out;
	};
	const zhFlat = flatten(loadTsObj(zhSrc).bubu.workbench);
	const enFlat = flatten(loadTsObj(enSrc).bubu.workbench);
	assert.deepEqual(Object.keys(zhFlat).sort(), Object.keys(enFlat).sort(), 'workbench zh-cn and en i18n keys must match 100%');
	for (const k of Object.keys(zhFlat)) {
		const zhVars = [...zhFlat[k].matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		const enVars = [...enFlat[k].matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
		assert.deepEqual(zhVars, enVars, `workbench i18n interpolation vars mismatch on key: ${k}`);
		assert.equal(/[\u4e00-\u9fff]/.test(enFlat[k]), false, `workbench en key ${k} must not contain Chinese`);
	}

	for (const rel of [
		'web/src/components/bubusentry/SavedViewsBar.vue',
		'web/src/components/bubusentry/ShortcutHelpDialog.vue',
		'web/src/composables/useWorkbenchShortcuts.ts',
	]) {
		const src = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const stripped = src.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
		assert.equal(/[\u4e00-\u9fff]/.test(stripped), false, `${rel} must have zero hardcoded Chinese`);
		assert.equal(/\bisEn\s*\?/.test(stripped), false, `${rel} must not use isEn ? ternaries`);
		assert.equal(src.split('\n').length <= 800, true, `${rel} must stay <= 800 lines`);
	}

	// Verify API paths
	const wsApiSrc = fs.readFileSync(path.join(repoRoot, 'web/src/api/bubusentry/workspace.ts'), 'utf8');
	assert.equal(wsApiSrc.includes("'/api/v1/workspaces/saved-views/'"), true, 'savedViewApi must call /api/v1/workspaces/saved-views/');

	// Behavioral test of useWorkbenchShortcuts input/modal/IME/KeepAlive guards
	const scJs = esbuild.transformSync(
		fs.readFileSync(path.join(repoRoot, 'web/src/composables/useWorkbenchShortcuts.ts'), 'utf8'),
		{ loader: 'ts', format: 'cjs' }
	).code;
	const scMod = { exports: {} };
	new Function('require', 'module', 'exports', scJs)(
		(id) => (id === 'vue' ? vue : {}),
		scMod,
		scMod.exports
	);
	const { shouldIgnoreWorkbenchShortcut, isEditableEventTarget, hasBlockingModalOpen } = scMod.exports;
	assert.equal(isEditableEventTarget({ tagName: 'INPUT' }), true, 'INPUT must suppress shortcuts');
	assert.equal(isEditableEventTarget({ tagName: 'TEXTAREA' }), true, 'TEXTAREA must suppress shortcuts');
	assert.equal(isEditableEventTarget({ tagName: 'DIV', isContentEditable: true }), true, 'contenteditable must suppress shortcuts');
	assert.equal(isEditableEventTarget({ tagName: 'BODY', isContentEditable: false }), false, 'BODY allows shortcuts');
	assert.equal(
		shouldIgnoreWorkbenchShortcut({ isComposing: true, defaultPrevented: false, ctrlKey: false, metaKey: false, altKey: false, target: { tagName: 'BODY' } }),
		true,
		'IME composing must suppress shortcuts'
	);
	assert.equal(
		shouldIgnoreWorkbenchShortcut({ isComposing: false, defaultPrevented: false, ctrlKey: true, metaKey: false, altKey: false, target: { tagName: 'BODY' } }),
		true,
		'Ctrl modifier must suppress shortcuts'
	);

	// R03: Secondary <el-drawer> (e.g. PipelineSimulatorDrawer) must block shortcuts while primary FocusDetailDrawer does not
	const prevDocument = globalThis.document;
	const prevWindow = globalThis.window;
	try {
		const makeOverlayNode = (display) => ({
			style: { display },
			closest: () => ({ style: { display } }),
		});
		globalThis.window = { getComputedStyle: (el) => ({ display: el?.style?.display || 'block', visibility: 'visible' }) };
		globalThis.document = {
			querySelectorAll: (sel) => {
				assert.equal(sel.includes('.el-drawer:not(.ah-focus-drawer)'), true, 'selector must check secondary drawers');
				return [makeOverlayNode('block')];
			},
		};
		assert.equal(hasBlockingModalOpen(), true, 'Visible secondary drawer must block shortcuts');
		assert.equal(
			shouldIgnoreWorkbenchShortcut({ isComposing: false, defaultPrevented: false, ctrlKey: false, metaKey: false, altKey: false, target: { tagName: 'BODY' } }),
			true,
			'Shortcuts must be ignored while secondary drawer is open'
		);
		globalThis.document = {
			querySelectorAll: () => [makeOverlayNode('none')],
		};
		assert.equal(hasBlockingModalOpen(), false, 'Hidden secondary drawer must not block shortcuts');
		assert.equal(
			shouldIgnoreWorkbenchShortcut(
				{ isComposing: false, defaultPrevented: false, ctrlKey: false, metaKey: false, altKey: false, target: { tagName: 'BODY' } },
				false,
				() => true
			),
			true,
			'isBlocked callback must suppress shortcuts'
		);
	} finally {
		globalThis.document = prevDocument;
		globalThis.window = prevWindow;
	}

	// R01 & R02: Execute real pure helpers from useIncidentActions.ts and useAlertActions.ts
	const loadTsHelpers = (relPath) => {
		const js = esbuild.transformSync(fs.readFileSync(path.join(repoRoot, relPath), 'utf8'), { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('require', 'module', 'exports', js)((id) => (id === 'vue' ? vue : {}), mod, mod.exports);
		return mod.exports;
	};
	const incActionsMod = loadTsHelpers('web/src/views/bubusentry/incidents/useIncidentActions.ts');
	const alertActionsMod = loadTsHelpers('web/src/views/bubusentry/alerts/useAlertActions.ts');

	// R01 Incidents: closed drawer + stale activeIncident + empty selection -> strictly silent!
	assert.equal(
		incActionsMod.resolveIncidentShortcutTarget({
			action: 'ack',
			canHandle: true,
			detailDrawerVisible: false,
			activeIncident: { id: 1, status: 'triggered' },
			selectedIds: [],
		}),
		null,
		'Closed incident drawer with stale activeIncident must stay silent on ack'
	);
	// R01 Incidents: closed drawer + checked items -> batch action!
	assert.equal(
		incActionsMod.resolveIncidentShortcutTarget({
			action: 'snooze',
			canHandle: true,
			detailDrawerVisible: false,
			activeIncident: { id: 1, status: 'triggered' },
			selectedIds: [5, 6],
		}),
		'batch',
		'Closed incident drawer with checked rows must trigger batch action'
	);
	// R01 Incidents: open drawer on already-acked incident + checked rows -> silent on ack (no bleed to background)
	assert.equal(
		incActionsMod.resolveIncidentShortcutTarget({
			action: 'ack',
			canHandle: true,
			detailDrawerVisible: true,
			activeIncident: { id: 1, status: 'acknowledged' },
			selectedIds: [5],
		}),
		null,
		'Open drawer on acknowledged incident must not bleed ack to background selection'
	);
	// R01 Incidents: open drawer on triggered incident -> single action
	assert.equal(
		incActionsMod.resolveIncidentShortcutTarget({
			action: 'ack',
			canHandle: true,
			detailDrawerVisible: true,
			activeIncident: { id: 1, status: 'triggered' },
			selectedIds: [5],
		}),
		'single',
		'Open drawer on triggered incident must target single incident'
	);

	// R01 Alerts: closed drawer + stale selectedAlert + no checked -> []
	assert.deepEqual(
		alertActionsMod.resolveAlertShortcutTargetIds({
			canHandle: true,
			detailDrawerVisible: false,
			selectedAlert: { id: 10, handling_status: 'unhandled' },
			checkedAlertIds: [],
			alerts: [{ id: 10, handling_status: 'unhandled' }],
		}),
		[],
		'Closed alert drawer with stale selectedAlert must stay silent'
	);
	// R01 Alerts: closed drawer + checked items (filters out already closed alerts)
	assert.deepEqual(
		alertActionsMod.resolveAlertShortcutTargetIds({
			canHandle: true,
			detailDrawerVisible: false,
			selectedAlert: { id: 10, handling_status: 'unhandled' },
			checkedAlertIds: [11, 12],
			alerts: [
				{ id: 11, handling_status: 'unhandled' },
				{ id: 12, handling_status: 'closed' },
			],
		}),
		[11],
		'Closed alert drawer with checked rows must target open checked alerts'
	);
	// R01 Alerts: open drawer on open alert -> [selectedAlert.id]
	assert.deepEqual(
		alertActionsMod.resolveAlertShortcutTargetIds({
			canHandle: true,
			detailDrawerVisible: true,
			selectedAlert: { id: 10, handling_status: 'processing' },
			checkedAlertIds: [11, 12],
			alerts: [{ id: 10, handling_status: 'processing' }],
		}),
		[10],
		'Open alert drawer must target open drawer alert'
	);

	// R02 & R05: Incidents "all statuses" + team/assignee round-trip and list query params
	const builtAll = incActionsMod.buildIncidentSavedFilters({
		scope: 'all',
		status: '',
		severity: '',
		search: '',
		only_warroom: false,
		team: 8,
		assignee: 17,
	});
	assert.equal(builtAll.status, 'all', 'All statuses ("") must serialize as "all"');
	assert.deepEqual([builtAll.team, builtAll.assignee], [8, 17], 'Incident saved filters must preserve team & assignee');
	const restoredAll = { scope: 'mine', status: 'triggered,acknowledged', severity: 'P0', search: 'x', only_warroom: true, team: null, assignee: null };
	incActionsMod.applyIncidentSavedFilters(restoredAll, builtAll);
	assert.equal(restoredAll.status, '', 'Restoring "all" saved status must yield "" (All statuses)');
	assert.deepEqual([restoredAll.team, restoredAll.assignee], [8, 17], 'Restoring incident view must keep team & assignee');
	const listParams = incActionsMod.buildIncidentListParams(restoredAll, 1, 30);
	assert.deepEqual([listParams.team, listParams.assignee], [8, 17], 'Incident list params must include team & assignee');
	const restoredDefault = { scope: 'all', status: '', severity: '', search: '', only_warroom: false, team: 8, assignee: 17 };
	incActionsMod.applyIncidentSavedFilters(restoredDefault, { scope: 'mine' });
	assert.equal(restoredDefault.status, 'triggered,acknowledged', 'Omitted status defaults to active statuses');
	assert.deepEqual([restoredDefault.team, restoredDefault.assignee], [null, null], 'Omitted team/assignee reset to null');

	// R04: fetchAllWorkspacePages follows pagination past 20 items
	const pagedItems = await incActionsMod.fetchAllWorkspacePages(async (page) => ({
		results: page === 1 ? Array.from({ length: 20 }, (_, i) => i + 1) : [21],
		next: page === 1 ? '?page=2' : null,
	}));
	assert.equal(pagedItems.length, 21, 'fetchAllWorkspacePages must load all paginated workspace members/teams');

	// R05 (Alerts): timeRange starts_from/ends_at round-trip
	const alertFiltersMod = loadTsHelpers('web/src/views/bubusentry/alerts/useAlertFilters.ts');
	const checkedIdsRef = vue.ref([99]);
	const af = alertFiltersMod.useAlertFilters({
		t: (k) => k,
		route: { query: {} },
		router: { replace() {} },
		alertPageSize: 20,
		checkedAlertIds: checkedIdsRef,
		selectedLabels: vue.ref([]),
		applyFilters: () => {},
	});
	af.timeRange.value = [new Date('2026-12-20T02:00:00.000Z'), new Date('2026-12-20T03:00:00.000Z')];
	assert.deepEqual(checkedIdsRef.value, [], 'Manual filter change must clear stale checkedAlertIds');
	const snapWithTime = af.savedFiltersSnapshot.value;
	assert.equal(snapWithTime.starts_from, '2026-12-20T02:00:00.000Z');
	assert.equal(snapWithTime.ends_at, '2026-12-20T03:00:00.000Z');
	af.timeRange.value = null;
	af.applySavedViewFilters(snapWithTime);
	assert.equal(af.timeRange.value?.[0]?.toISOString(), '2026-12-20T02:00:00.000Z');
	assert.equal(af.timeRange.value?.[1]?.toISOString(), '2026-12-20T03:00:00.000Z');

	// Behavioral mount test of SavedViewsBar: race guard on workspace switch + VIEWER personal create + apply
	const compileLocal = (relPath, mocks) => {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const { descriptor } = parseSfc(raw, { filename: relPath });
		const compiled = compileScript(descriptor, { id: relPath });
		const js = esbuild.transformSync(compiled.content, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('require', 'module', 'exports', js)(
			(id) => {
				if (id in mocks) return mocks[id];
				throw new Error(`Unexpected import ${id} in ${relPath}`);
			},
			mod,
			mod.exports
		);
		const comp = mod.exports.default || mod.exports;
		comp.render = () => vue.h('div');
		return comp;
	};
	const wsState = vue.reactive({ activeWorkspaceId: 1 });
	const ws1Req = deferred();
	const ws2Req = deferred();
	const iconsProxy = new Proxy({}, { get: () => vue.defineComponent({ render: () => vue.h('span') }) });
	const svComp = compileLocal('web/src/components/bubusentry/SavedViewsBar.vue', {
		vue,
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'element-plus': { ElMessage: { success() {}, warning() {} }, ElMessageBox: { confirm: async () => {} } },
		'@element-plus/icons-vue': iconsProxy,
		'/@/stores/workspace': { useWorkspaceStore: () => wsState },
		'/@/utils/configHealthI18n': { configHealthCheckLabel: (_t, k) => k },
		'/@/api/bubusentry/workspace': {
			savedViewApi: {
				list: () => (wsState.activeWorkspaceId === 1 ? ws1Req.promise : ws2Req.promise),
				create: async (d) => ({ id: 99, workspace: wsState.activeWorkspaceId, can_edit: true, ...d }),
				update: async (id, d) => ({ id, ...d }),
				remove: async () => {},
			},
		},
	});
	let exposed = null;
	const root = vue.defineComponent({
		setup() {
			const r = vue.ref(null);
			vue.onMounted(() => {
				exposed = r.value;
			});
			return () =>
				vue.h(svComp, {
					ref: r,
					pageType: 'incidents',
					canManageWorkspace: false,
					currentFilters: { scope: 'mine' },
					activeViewId: null,
				});
		},
	});
	const renderer = vue.createRenderer({
		patchProp() {},
		insert() {},
		remove() {},
		createElement: () => ({}),
		createText: () => ({}),
		createComment: () => ({}),
		setText() {},
		setElementText() {},
		parentNode: () => null,
		nextSibling: () => null,
	});
	const app = renderer.createApp(root);
	app.mount({});
	wsState.activeWorkspaceId = 2;
	await vue.nextTick();
	ws2Req.resolve([{ id: 20, name: 'WS2 View', scope: 'workspace', filters_json: {}, can_edit: false, is_pinned: false }]);
	await new Promise((r) => setTimeout(r, 15));
	assert.equal(exposed.views.length, 1);
	assert.equal(exposed.views[0].name, 'WS2 View');
	// Late WS1 response must be discarded!
	ws1Req.resolve([{ id: 10, name: 'Stale WS1 View', scope: 'personal', filters_json: {}, can_edit: true, is_pinned: false }]);
	await new Promise((r) => setTimeout(r, 15));
	assert.equal(exposed.views[0].name, 'WS2 View', 'Late WS1 SavedViews response must not overwrite WS2');
	app.unmount();

	// Verify page wiring + R04 filter-reset & zero-hit guard wiring
	const scopeBarSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/incidents/IncidentScopeBar.vue'), 'utf8');
	const incSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/incidents/index.vue'), 'utf8');
	const alertSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/index.vue'), 'utf8');
	const alertFilterSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/useAlertFilters.ts'), 'utf8');
	const incActionSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/incidents/useIncidentActions.ts'), 'utf8');
	assert.equal(scopeBarSrc.includes("emit('batch-snooze')"), true, 'IncidentScopeBar must emit batch-snooze');
	assert.equal(scopeBarSrc.includes("emit('batch-reassign')"), true, 'IncidentScopeBar must emit batch-reassign');
	assert.equal(incSrc.includes('<SavedViewsBar'), true, 'incidents/index.vue must mount SavedViewsBar');
	assert.equal(incSrc.includes('<ShortcutHelpDialog'), true, 'incidents/index.vue must mount ShortcutHelpDialog');
	assert.equal(incSrc.includes("triggerIncidentShortcutAction('ack')"), true, 'incidents/index.vue must route shortcuts through triggerIncidentShortcutAction');
	assert.equal(alertSrc.includes('<SavedViewsBar'), true, 'alerts/index.vue must mount SavedViewsBar');
	assert.equal(alertSrc.includes('<ShortcutHelpDialog'), true, 'alerts/index.vue must mount ShortcutHelpDialog');
	assert.equal(alertSrc.includes("triggerAlertShortcutAction('process')"), true, 'alerts/index.vue must route shortcuts through triggerAlertShortcutAction');
	assert.equal(incSrc.includes('selectedIds.value = selectedIds.value.filter((id) => visibleIds.has(id))'), true, 'incidents/index.vue must prune hidden selectedIds on list replacement');
	assert.equal(incSrc.includes('if (!isAppend) loading.value = false;'), true, 'incidents/index.vue must clear loading when a silent fetch supersedes visible fetch');
	assert.equal(alertFilterSrc.includes('activeSavedViewId.value = null'), true, 'useAlertFilters must clear activeSavedViewId on reset/manual edit');
	assert.equal(incActionSrc.includes('workbench.batch.snoozeNoTarget'), true, 'useIncidentActions must handle zero-hit snooze');
	assert.equal(incActionSrc.includes('workbench.batch.reassignNoTarget'), true, 'useIncidentActions must handle zero-hit reassign');
}

// =========================================================================
// Test 26 (Sprint 20-04): Noise-to-Rule Prefill Flow & Silences Modular Split
// =========================================================================
async function testSprint2004NoiseToRuleAndSilenceSplit() {
	const vue = require('vue');
	const { parse: parseSfc, compileScript } = require('@vue/compiler-sfc');
	// 1. i18n zero-Chinese / zero-ternary / <= 800 lines guard on all new & split S20-04 files
	for (const rel of [
		'web/src/utils/ruleDraftPrefill.ts',
		'web/src/views/bubusentry/silences/index.vue',
		'web/src/views/bubusentry/silences/SilenceRuleDialog.vue',
		'web/src/views/bubusentry/analytics/AnalyticsTopNoiseCard.vue',
	]) {
		const src = fs.readFileSync(path.join(repoRoot, rel), 'utf8');
		const stripped = src.replace(/<!--[\s\S]*?-->/g, '').replace(/\/\*[\s\S]*?\*\//g, '').replace(/\/\/.*$/gm, '');
		assert.equal(/[\u4e00-\u9fff]/.test(stripped), false, `${rel} must have zero hardcoded Chinese`);
		assert.equal(/\bisEn\s*\?/.test(stripped), false, `${rel} must not use isEn ? ternaries`);
		assert.equal(src.split('\n').length <= 800, true, `${rel} must stay <= 800 lines`);
	}

	// 2. Execute real pure helpers from web/src/utils/ruleDraftPrefill.ts
	const prefillJs = esbuild.transformSync(
		fs.readFileSync(path.join(repoRoot, 'web/src/utils/ruleDraftPrefill.ts'), 'utf8'),
		{ loader: 'ts', format: 'cjs' }
	).code;
	const prefillMod = { exports: {} };
	new Function('require', 'module', 'exports', prefillJs)(() => ({}), prefillMod, prefillMod.exports);
	const {
		saveRuleDraftPrefill,
		consumeRuleDraftPrefill,
		clearRuleDraftPrefill,
		getRuleDraftRouteLocation,
		buildSuggestedRuleName,
		buildMatchersFromAlert,
		buildMatchersFromNoiseRow,
	} = prefillMod.exports;

	// 2a. Alert matcher extraction prioritizes explicitly selected drawer labels & normalizes canonical keys (R02)
	assert.deepEqual(
		buildMatchersFromAlert(
			{ title: 'DiskFull', host: 'db-01', severity: 'P2', labels_json: { severity: 'warning', service: 'pg', env: 'prod' } },
			['severity:warning', 'env:prod', 'service:pg']
		),
		[
			{ key: 'severity', op: '=', value: 'P2' },
			{ key: 'env', op: '=', value: 'prod' },
			{ key: 'service', op: '=', value: 'pg' },
		],
		'Selected canonical label (e.g. severity:warning) must resolve to normalized top-level value (P2)'
	);
	// 2b. Alert without labels includes title alongside host to prevent overly broad host-only silencing
	assert.deepEqual(
		buildMatchersFromAlert({ title: 'DiskFull', host: 'db-01', severity: 'P1', labels_json: {} }),
		[
			{ key: 'host', op: '=', value: 'db-01' },
			{ key: 'title', op: '=', value: 'DiskFull' },
		],
		'Alert without labels must add title alongside host to avoid broad host-only rules'
	);
	// 2c. Alert with high-signal labels picks host + high-signal labels
	assert.deepEqual(
		buildMatchersFromAlert({
			title: 'HighCPU',
			host: 'web-01',
			labels_json: { alertname: 'NodeCPUHigh', service: 'checkout', env: 'prod', extra: 'ignore' },
		}),
		[
			{ key: 'host', op: '=', value: 'web-01' },
			{ key: 'alertname', op: '=', value: 'NodeCPUHigh' },
			{ key: 'service', op: '=', value: 'checkout' },
			{ key: 'env', op: '=', value: 'prod' },
		]
	);

	// 2d. Top Noise row matcher builders (title / host / integration_id preferred over name for duplicate-name safety)
	assert.deepEqual(buildMatchersFromNoiseRow('noise_title', { title: 'OOMKilled', severity: 'P1' }), [
		{ key: 'title', op: '=', value: 'OOMKilled' },
		{ key: 'severity', op: '=', value: 'P1' },
	]);
	assert.deepEqual(buildMatchersFromNoiseRow('noise_host', { host: 'worker-9' }), [
		{ key: 'host', op: '=', value: 'worker-9' },
	]);
	assert.deepEqual(buildMatchersFromNoiseRow('noise_integration', { integration_id: 42, name: 'Prom-Core' }), [
		{ key: 'integration_id', op: '=', value: '42' },
	]);
	assert.deepEqual(buildMatchersFromNoiseRow('noise_integration', { name: 'Prom-Core' }), [
		{ key: 'integration_name', op: '=', value: 'Prom-Core' },
	]);

	// 2e. Suggested rule name builder truncates cleanly at maxLen
	const longName = buildSuggestedRuleName('Silence', 'A'.repeat(100), 64);
	assert.equal(longName.length <= 64, true, 'Suggested rule name must stay <= 64 chars');
	assert.equal(longName.startsWith('Silence · '), true);

	// 2f. One-shot consumption, target isolation, expiry, and cross-workspace discard
	clearRuleDraftPrefill();
	const d1 = saveRuleDraftPrefill({
		workspaceId: 7,
		target: 'drop',
		matchers: [{ key: 'integration_name', op: '=', value: 'Prom-Core' }],
		suggestedName: 'Drop · Prom-Core',
		sourceKind: 'noise_integration',
		sourceLabel: 'Prom-Core',
	});
	assert.deepEqual(getRuleDraftRouteLocation(d1), {
		path: '/bubusentry/inhibits',
		query: { tab: 'drops', prefill: d1.id },
	});
	assert.equal(consumeRuleDraftPrefill('silence', 7), null, 'Wrong target page must not consume drop draft');
	const consumed = consumeRuleDraftPrefill('drop', 7);
	assert.equal(consumed?.id, d1.id, 'Matching target & workspace must consume draft');
	assert.equal(consumeRuleDraftPrefill('drop', 7), null, 'Draft must be strictly one-shot');

	// Cross-workspace isolation: consuming from workspace 8 immediately discards workspace 7 draft
	saveRuleDraftPrefill({
		workspaceId: 7,
		target: 'routing',
		matchers: [{ key: 'host', op: '=', value: 'h1' }],
		suggestedName: 'Route · h1',
		sourceKind: 'noise_host',
		sourceLabel: 'h1',
	});
	assert.equal(consumeRuleDraftPrefill('routing', 8), null, 'Cross-workspace consume must return null');
	assert.equal(consumeRuleDraftPrefill('routing', 7), null, 'Cross-workspace mismatch must discard stale draft');

	// Expired draft (> 5 minutes) must be discarded
	const dExp = saveRuleDraftPrefill({
		workspaceId: 7,
		target: 'silence',
		matchers: [{ key: 'host', op: '=', value: 'h1' }],
		suggestedName: 'Silence · h1',
		sourceKind: 'noise_host',
		sourceLabel: 'h1',
	});
	assert.equal(consumeRuleDraftPrefill('silence', 7, dExp.createdAt + 6 * 60 * 1000), null, 'Expired draft must be discarded');

	// 3. Behavioral mount test for split silences/index.vue: workspace switch race guard
	const compileSfc = (relPath, mocks) => {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const { descriptor } = parseSfc(raw, { filename: relPath });
		const compiled = compileScript(descriptor, { id: relPath });
		const js = esbuild.transformSync(compiled.content, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('require', 'module', 'exports', js)(
			(id) => {
				if (id in mocks) return mocks[id];
				throw new Error(`Unexpected import ${id} in ${relPath}`);
			},
			mod,
			mod.exports
		);
		const comp = mod.exports.default || mod.exports;
		comp.render = () => vue.h('div');
		return comp;
	};
	const wsStore = vue.reactive({
		loaded: true,
		activeWorkspaceId: 1,
		activeCapabilities: { can_handle: true, can_configure: true },
		fetchPermissions: async () => {},
	});
	const ws1Res = deferred();
	const ws2Res = deferred();
	const stubComp = vue.defineComponent({
		setup(_, { expose }) {
			const calls = [];
			expose({
				openCreate: (p) => calls.push(['openCreate', p]),
				openEdit: (r) => calls.push(['openEdit', r]),
				close: () => calls.push(['close']),
				resetWorkspaceState: () => calls.push(['reset']),
				calls,
			});
			return () => vue.h('div');
		},
	});
	const silencesComp = compileSfc('web/src/views/bubusentry/silences/index.vue', {
		vue,
		'vue-router': { useRoute: () => ({ path: '/bubusentry/silences', query: {} }), useRouter: () => ({ push() {}, replace() {} }) },
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'element-plus': { ElMessage: { success() {}, warning() {} }, ElMessageBox: { confirm: async () => {} } },
		'/@/api/bubusentry/alert': {
			silenceApi: {
				list: () => (wsStore.activeWorkspaceId === 1 ? ws1Res.promise : ws2Res.promise),
				update: async () => ({}),
				remove: async () => {},
			},
		},
		'/@/components/bubusentry/PaginationBar.vue': stubComp,
		'/@/components/bubusentry/TableSearchInput.vue': stubComp,
		'/@/stores/workspace': { useWorkspaceStore: () => wsStore },
		'/@/utils/bubuDomainI18n': { weekdayLabel: (d) => String(d) },
		'/@/utils/ruleDraftPrefill': prefillMod.exports,
		'./SilenceRuleDialog.vue': stubComp,
	});
	const renderer = vue.createRenderer({
		patchProp() {},
		insert() {},
		remove() {},
		createElement: () => ({}),
		createText: () => ({}),
		createComment: () => ({}),
		setText() {},
		setElementText() {},
		parentNode: () => null,
		nextSibling: () => null,
	});
	const app = renderer.createApp(silencesComp);
	const vm = app.mount({});
	await vue.nextTick();
	wsStore.activeWorkspaceId = 2;
	await vue.nextTick();
	ws2Res.resolve({ results: [{ id: 202, name: 'WS2 Rule', mode: 'once', is_active: true, matchers: [] }], count: 1 });
	await new Promise((r) => setTimeout(r, 15));
	ws1Res.resolve({ results: [{ id: 101, name: 'Stale WS1 Rule', mode: 'once', is_active: true, matchers: [] }], count: 1 });
	await new Promise((r) => setTimeout(r, 15));
	assert.equal(vm.$.setupState.rules.length, 1);
	assert.equal(vm.$.setupState.rules[0].id, 202, 'Late WS1 silences response must not overwrite WS2');
	app.unmount();

	// 4. Wiring assertions across entrypoints and target rule pages
	const detailBodySrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertDetailBody.vue'), 'utf8');
	const topNoiseSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/analytics/AnalyticsTopNoiseCard.vue'), 'utf8');
	const silencesSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/silences/index.vue'), 'utf8');
	const inhibitsSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/inhibits/index.vue'), 'utf8');
	const routingSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/routing/index.vue'), 'utf8');
	assert.equal(detailBodySrc.includes('handleCreateRuleFromAlert'), true, 'AlertDetailBody must wire noise-to-rule dropdown');
	assert.equal(topNoiseSrc.includes('handleGovernAction'), true, 'AnalyticsTopNoiseCard must wire noise-to-rule governance column');
	assert.equal(silencesSrc.includes('<SilenceRuleDialog'), true, 'silences/index.vue must mount extracted SilenceRuleDialog');
	assert.equal(silencesSrc.includes("consumeRuleDraftPrefill('silence'"), true, 'silences/index.vue must consume silence prefill');
	assert.equal(inhibitsSrc.includes("consumeRuleDraftPrefill('drop'"), true, 'inhibits/index.vue must consume drop prefill');
	assert.equal(inhibitsSrc.includes("consumeRuleDraftPrefill('inhibit'"), true, 'inhibits/index.vue must consume inhibit prefill');
	assert.equal(routingSrc.includes("consumeRuleDraftPrefill('routing'"), true, 'routing/index.vue must consume routing prefill');

	// 5. S20-04-R01: Cross-dimension "View matching alerts" route jump under KeepAlive clears stale filters & saved view
	const alertFilterJs = esbuild.transformSync(
		fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/useAlertFilters.ts'), 'utf8'),
		{ loader: 'ts', format: 'cjs' }
	).code;
	const alertFilterMod = { exports: {} };
	new Function('require', 'module', 'exports', alertFilterJs)((id) => (id === 'vue' ? vue : {}), alertFilterMod, alertFilterMod.exports);
	const mockRoute = vue.reactive({ query: { host: 'db-01' } });
	const afR01 = alertFilterMod.exports.useAlertFilters({
		t: (k) => k,
		route: mockRoute,
		router: { replace() {} },
		alertPageSize: 20,
		checkedAlertIds: vue.ref([]),
		selectedLabels: vue.ref([]),
		applyFilters: () => {},
	});
	afR01.activeSavedViewId.value = 99;
	afR01.syncFocusFromRoute();
	assert.equal(afR01.hostFilter.value, 'db-01');
	assert.equal(afR01.activeSavedViewId.value, null, 'Route filter jump must clear activeSavedViewId');
	// Jump from Analytics "Top Noise by Integration" while alerts view is kept alive
	mockRoute.query = { integration: '5' };
	afR01.syncFocusFromRoute();
	assert.deepEqual(afR01.selectedIntegrationIds.value, [5]);
	assert.equal(afR01.hostFilter.value, '', 'Cross-dimension route jump must clear stale hostFilter');
	assert.equal(afR01.searchText.value, '', 'Cross-dimension route jump must clear stale searchText');
	// Jump to "Top Noise by Title"
	mockRoute.query = { search: 'HighCPU' };
	afR01.syncFocusFromRoute();
	assert.equal(afR01.searchText.value, 'HighCPU');
	assert.deepEqual(afR01.selectedIntegrationIds.value, [], 'Cross-dimension route jump must clear stale selectedIntegrationIds');
}

// =========================================================================
// Test 27 (Sprint 20 UX Polish): UX-01..UX-07 Walkthrough Fixes
// =========================================================================
async function testSprint20UxWalkthroughPolish() {
	const vue = require('vue');
	const { parse: parseSfc, compileScript } = require('@vue/compiler-sfc');
	const compileLocal = (relPath, mocks) => {
		const raw = fs.readFileSync(path.join(repoRoot, relPath), 'utf8');
		const { descriptor } = parseSfc(raw, { filename: relPath });
		const compiled = compileScript(descriptor, { id: relPath });
		const js = esbuild.transformSync(compiled.content, { loader: 'ts', format: 'cjs' }).code;
		const mod = { exports: {} };
		new Function('require', 'module', 'exports', js)(
			(id) => {
				if (id in mocks) return mocks[id];
				throw new Error(`Unexpected import ${id} in ${relPath}`);
			},
			mod,
			mod.exports
		);
		const comp = mod.exports.default || mod.exports;
		comp.render = () => vue.h('div');
		return comp;
	};
	const renderer = vue.createRenderer({
		patchProp() {},
		insert() {},
		remove() {},
		createElement: () => ({}),
		createText: () => ({}),
		createComment: () => ({}),
		setText() {},
		setElementText() {},
		parentNode: () => null,
		nextSibling: () => null,
	});

	// 1. i18n parity check across all 5 touched domains (workbench, routing, simulator, configHealth, alerts)
	const loadTsObj = (src) => {
		const js = esbuild.transformSync(src.replace(/export\s+default/, 'module.exports ='), { loader: 'ts', format: 'cjs' }).code;
		const m = { exports: {} };
		new Function('module', 'exports', js)(m, m.exports);
		return m.exports;
	};
	const flatten = (obj, prefix = '') => {
		const out = {};
		for (const [k, v] of Object.entries(obj || {})) {
			const nk = prefix ? `${prefix}.${k}` : k;
			if (v && typeof v === 'object' && !Array.isArray(v)) Object.assign(out, flatten(v, nk));
			else out[nk] = String(v);
		}
		return out;
	};
	for (const domain of ['workbench', 'routing', 'simulator', 'configHealth', 'alerts', 'oncall']) {
		const zh = flatten(loadTsObj(fs.readFileSync(path.join(repoRoot, `web/src/i18n/pages/bubusentry/${domain}/zh-cn.ts`), 'utf8')));
		const en = flatten(loadTsObj(fs.readFileSync(path.join(repoRoot, `web/src/i18n/pages/bubusentry/${domain}/en.ts`), 'utf8')));
		assert.deepEqual(Object.keys(zh).sort(), Object.keys(en).sort(), `${domain} zh-cn and en i18n keys must match 100%`);
		for (const k of Object.keys(zh)) {
			const zhVars = [...zh[k].matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
			const enVars = [...en[k].matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
			assert.deepEqual(zhVars, enVars, `${domain} i18n interpolation vars mismatch on ${k}`);
			assert.equal(/[\u4e00-\u9fff]/.test(en[k]), false, `${domain} en key ${k} must not contain Chinese`);
		}
	}

	// 2. UX-01: SavedViewsBar toggle-off active view, dblclick suppresses apply, empty filter guard, visible edit/delete icons
	const wsState = vue.reactive({ activeWorkspaceId: 1 });
	const iconsProxy = new Proxy({}, { get: () => vue.defineComponent({ render: () => vue.h('span') }) });
	const warnCalls = [];
	const svComp = compileLocal('web/src/components/bubusentry/SavedViewsBar.vue', {
		vue,
		'vue-i18n': { useI18n: () => ({ t: (k) => k }) },
		'element-plus': {
			ElMessage: { success() {}, warning(m) { warnCalls.push(m); } },
			ElMessageBox: { confirm: async () => {} },
		},
		'@element-plus/icons-vue': iconsProxy,
		'/@/stores/workspace': { useWorkspaceStore: () => wsState },
		'/@/api/bubusentry/workspace': {
			savedViewApi: {
				list: async () => [
					{ id: 11, name: 'My P0 View', scope: 'personal', filters_json: { severities: ['P0'] }, can_edit: true, is_pinned: false },
				],
				create: async (d) => ({ id: 99, ...d }),
				update: async (id, d) => ({ id, ...d }),
				remove: async () => {},
			},
		},
	});
	const emittedApplies = [];
	const emittedClears = [];
	const activeIdState = vue.ref(null);
	const filtersState = vue.ref({ severities: [], statuses: [], search: '', host: '' });
	let svExposed = null;
	const svRoot = vue.defineComponent({
		setup() {
			const r = vue.ref(null);
			vue.onMounted(() => { svExposed = r.value; });
			return () =>
				vue.h(svComp, {
					ref: r,
					pageType: 'alerts',
					canManageWorkspace: true,
					currentFilters: filtersState.value,
					activeViewId: activeIdState.value,
					'onUpdate:activeViewId': (v) => { activeIdState.value = v; },
					onApply: (f, v) => emittedApplies.push({ f, id: v.id }),
					onClear: () => emittedClears.push(true),
				});
		},
	});
	const svApp = renderer.createApp(svRoot);
	svApp.mount({});
	await new Promise((r) => setTimeout(r, 20));
	// Empty filter guard
	assert.equal(svExposed.hasMeaningfulFilters, false, 'Empty alert filters must report hasMeaningfulFilters=false');
	svExposed.openCreate();
	assert.equal(warnCalls.length, 1, 'openCreate with empty filters must warn instead of opening empty create');
	filtersState.value = { severities: ['P0'] };
	await vue.nextTick();
	assert.equal(svExposed.hasMeaningfulFilters, true, 'Non-empty severity filter must enable Save View');
	// Double-click editable pill must NOT fire list apply
	const v11 = svExposed.views[0];
	svExposed.handlePillClick(v11, { detail: 1 });
	svExposed.handlePillClick(v11, { detail: 2 });
	svExposed.handlePillDblClick(v11);
	await new Promise((r) => setTimeout(r, 260));
	assert.equal(emittedApplies.length, 0, 'Double-clicking editable saved view must fire 0 list apply requests');
	// Single-click applies, second single-click deselects & emits clear
	svExposed.handlePillClick(v11, { detail: 1 });
	await new Promise((r) => setTimeout(r, 260));
	assert.equal(emittedApplies.length, 1, 'Single click must apply saved view');
	assert.equal(activeIdState.value, 11);
	svExposed.handlePillClick(v11, { detail: 1 });
	await new Promise((r) => setTimeout(r, 260));
	assert.equal(activeIdState.value, null, 'Re-clicking active view must clear activeViewId');
	assert.equal(emittedClears.length, 1, 'Re-clicking active view must emit clear');
	svApp.unmount();

	const svSrc = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/SavedViewsBar.vue'), 'utf8');
	assert.equal(svSrc.includes('sv-pill-actions'), true, 'SavedViewsBar must render visible edit/delete action buttons');

	// 3. UX-02: routing/index.vue single-row actions + disabled channel danger styling
	const routingSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/routing/index.vue'), 'utf8');
	assert.equal(routingSrc.includes('isNotifyChannelActive'), true, 'routing/index.vue must check channel active status');
	assert.equal(routingSrc.includes('channel-name-disabled'), true, 'routing/index.vue must render disabled channels with strike-through danger styling');
	assert.equal(routingSrc.includes('flex-wrap: nowrap;'), true, 'routing/index.vue must keep toolbar single-row at desktop width');

	// 4. UX-03: PipelineSimulatorResult localizes enums + truncates/copies group_key; Drawer has sample fill
	const simResSrc = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/PipelineSimulatorResult.vue'), 'utf8');
	assert.equal(simResSrc.includes('stage1StatusMeta'), true, 'PipelineSimulatorResult must localize stage 1 status');
	assert.equal(simResSrc.includes('formatTraceStatus'), true, 'PipelineSimulatorResult must localize enrichment trace statuses');
	assert.equal(simResSrc.includes('noiseOutcomeLabel'), true, 'PipelineSimulatorResult must localize stage 3 noise outcome');
	assert.equal(simResSrc.includes('copyFullValue'), true, 'PipelineSimulatorResult must support copying full group key');
	const simDrawerSrc = fs.readFileSync(path.join(repoRoot, 'web/src/components/bubusentry/PipelineSimulatorDrawer.vue'), 'utf8');
	assert.equal(simDrawerSrc.includes('fillSampleNormalizedEvent'), true, 'PipelineSimulatorDrawer must offer Fill Sample Event button');

	// 5. UX-04: HomeConfigHealthCard nowrap + COLLAPSE_PREVIEW_LIMIT=3 + provider i18n + home clickable healthy popover
	const healthI18nJs = esbuild.transformSync(
		fs.readFileSync(path.join(repoRoot, 'web/src/utils/configHealthI18n.ts'), 'utf8'),
		{ loader: 'ts', format: 'cjs' }
	).code;
	const healthI18nModObj = { exports: {} };
	new Function('require', 'module', 'exports', healthI18nJs)(() => ({}), healthI18nModObj, healthI18nModObj.exports);
	const healthI18nMod = healthI18nModObj.exports;
	const zhHealth = loadTsObj(fs.readFileSync(path.join(repoRoot, 'web/src/i18n/pages/bubusentry/configHealth/zh-cn.ts'), 'utf8'));
	const tZh = (key, params = {}) => {
		const parts = key.replace(/^message\./, '').split('.');
		let cur = zhHealth;
		for (const p of parts) cur = cur?.[p];
		return String(cur || key).replace(/\{(\w+)\}/g, (_, n) => String(params[n] ?? ''));
	};
	const identityText = healthI18nMod.formatConfigHealthIssue(tZh, {
		id: 'id-1',
		check: 'identity',
		domain: 'notifications',
		severity: 'warning',
		code: 'identity_binding_missing',
		resource_type: 'notification_channel',
		resource_id: 1,
		resource_name: '飞书值班群',
		route_path: '/bubusentry/notifications',
		route_query: { tab: 'prefs' },
		details: { provider: 'feishu', provider_label: '飞书', total_target_users: 2, missing_count: 1, missing_users: ['张三'] },
		message: '',
	});
	assert.equal(identityText.includes('飞书'), true, 'identity_binding_missing must display localized platform name');
	assert.equal(identityText.includes('feishu'), false, 'identity_binding_missing must not leak raw provider code feishu');
	const healthCardSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/home/HomeConfigHealthCard.vue'), 'utf8');
	assert.equal(healthCardSrc.includes('flex-wrap: nowrap;'), true, 'HomeConfigHealthCard must keep tags aligned via nowrap');
	const homeSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/home/index.vue'), 'utf8');
	assert.equal(homeSrc.includes('home-health-pill-btn') && homeSrc.includes('<el-popover'), true, 'home/index.vue must render clickable healthy popover');

	// 6. UX-05/06/07: Drawer label hint, kbd shortcut button, resolved-only batch disable, global dialog scroll & oncall channel parity
	const detailBodySrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertDetailBody.vue'), 'utf8');
	assert.equal(detailBodySrc.includes('entryBtnWithLabels'), true, 'AlertDetailBody must show selected label count on Create Rule button');
	const topBarSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/alerts/AlertTopBar.vue'), 'utf8');
	assert.equal(topBarSrc.includes('kbd-chip'), true, 'AlertTopBar must show kbd shortcut trigger');
	const scopeBarSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/incidents/IncidentScopeBar.vue'), 'utf8');
	assert.equal(scopeBarSrc.includes('allSelectedResolved'), true, 'IncidentScopeBar must disable batch actions when all selected incidents are resolved');
	const themeSrc = fs.readFileSync(path.join(repoRoot, 'web/src/theme/bubusentry-modern.scss'), 'utf8');
	assert.equal(themeSrc.includes('max-height: calc(84vh - 120px) !important;'), true, 'Global .el-dialog__body must cap height safely for 900px viewports');
	const oncallSchedSrc = fs.readFileSync(path.join(repoRoot, 'web/src/views/bubusentry/oncall/OnCallSchedulesTab.vue'), 'utf8');
	assert.equal(oncallSchedSrc.includes('isNotifyChannelActive') && oncallSchedSrc.includes('channel-name-disabled'), true, 'OnCallSchedulesTab must render disabled channels with strike-through danger styling');
}

await testSprint1907PolicyUiAndCardReceipts();
await testSprint2001PipelineSimulatorDrawer();
await testSprint2002ConfigHealthCheck();
await testSprint2003WorkbenchSpeedPolish();
await testSprint2004NoiseToRuleAndSilenceSplit();
await testSprint20UxWalkthroughPolish();
console.log('ALL FRONTEND R4 BEHAVIOR TESTS PASSED');
console.log('ALL FRONTEND R5 BEHAVIOR TESTS PASSED');
console.log('ALL FRONTEND R6 BEHAVIOR TESTS PASSED');
console.log('ALL FRONTEND CONVERGENCE BEHAVIOR TESTS PASSED');
console.log('ALL FRONTEND SPRINT 17.1 PLUGIN METADATA TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18 EVIDENCE GUARD TESTS PASSED');
console.log('ALL FRONTEND INTEGRATIONS PLUGIN METADATA TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.1 APPEARANCE & I18N TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.3 FULL-SITE MODULAR I18N & COPY GUARD TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.5 STAGE C DECLARATIVE ROUTING & REACTIVE GUARDS TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.5 STAGE D NATIVE SYSTEM PAGES TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.5 STAGE E ZERO FASTCRUD & BUBU AVATAR TESTS PASSED');
console.log('ALL FRONTEND DRAWER KEEPALIVE & MULTI-LABEL TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.7 SCOPE & ONCALL REGRESSION TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.8 BATCH 3 VUE SFC SPLIT TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.8 BATCH 4 VUE SFC SPLIT TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.8 BATCH 5 VUE SFC SPLIT TESTS PASSED');
console.log('ALL FRONTEND SPRINT 18.8 CODEX REVIEW REGRESSION TESTS PASSED');
console.log('ALL FRONTEND HOME WORKBENCH & ROUTING TESTS PASSED');
console.log('ALL FRONTEND PLUGIN METADATA BILINGUAL I18N & FALLBACK TESTS PASSED');
console.log('ALL FRONTEND MULTI-RESOLUTION RESPONSIVE & CATALOG COLLAPSE TESTS PASSED');
console.log('ALL FRONTEND SPRINT 19-07 POLICY UI & CARD RECEIPTS TESTS PASSED');
console.log('ALL FRONTEND SPRINT 20-01 PIPELINE SIMULATOR TESTS PASSED');
console.log('ALL FRONTEND SPRINT 20-02 CONFIG HEALTH CHECK TESTS PASSED');
console.log('ALL FRONTEND SPRINT 20-03 WORKBENCH SPEED POLISH TESTS PASSED');
console.log('ALL FRONTEND SPRINT 20-04 NOISE-TO-RULE & SILENCES SPLIT TESTS PASSED');
console.log('ALL FRONTEND SPRINT 20 UX WALKTHROUGH POLISH TESTS PASSED');
