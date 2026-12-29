<script setup lang="ts">
import { computed, onActivated, onMounted, ref, watch } from 'vue';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
import { ElMessage, ElMessageBox } from 'element-plus';
import {
	topologyApi,
	type TopologyEdgeItem,
	type TopologyGraphEdge,
	type TopologyGraphItem,
	type TopologyGraphNode,
} from '/@/api/bubusentry/incident';
import { workspaceApi, type TeamItem } from '/@/api/bubusentry/workspace';
import PaginationBar from '/@/components/bubusentry/PaginationBar.vue';
import TableSearchInput from '/@/components/bubusentry/TableSearchInput.vue';
import { useWorkspaceStore } from '/@/stores/workspace';
import TopologyGraphSidebar from './TopologyGraphSidebar.vue';
import TopologySvgCanvas from './TopologySvgCanvas.vue';
import TopologyFormDialogs from './TopologyFormDialogs.vue';

const { t } = useI18n();

const route = useRoute();
const router = useRouter();
const workspaceStore = useWorkspaceStore();
const canHandle = computed(() => workspaceStore.activeCapabilities.can_handle);
const canConfigure = computed(() => workspaceStore.activeCapabilities.can_configure);

// Left Sidebar: Business Topology Catalog (`null` = Cross-business Global Merged View)
const graphsLoading = ref(false);
const graphs = ref<TopologyGraphItem[]>([]);
const teams = ref<TeamItem[]>([]);
const activeGraphId = ref<number | null>(null);
const activeGraph = computed(() => graphs.value.find((g) => g.id === activeGraphId.value) || null);

// Right Main Canvas: Edges & SVG Graph
const loading = ref(false);
const syncing = ref(false);
const edges = ref<TopologyEdgeItem[]>([]);
const total = ref(0);
const page = ref(1);
const pageSize = ref(20);
const searchText = ref('');
const selectedNodeId = ref<string | null>(null);

const graphNodes = ref<TopologyGraphNode[]>([]);
const graphEdges = ref<TopologyGraphEdge[]>([]);
const formDialogsRef = ref<InstanceType<typeof TopologyFormDialogs> | null>(null);

const sharedHubCount = computed(() => graphNodes.value.filter((n) => n.is_shared_hub).length);

function relationShortLabel(relType: string, fallback?: string): string {
	const map: Record<string, string> = {
		depends_on: t('message.bubu.topology.relShortDependsOn'),
		calls: t('message.bubu.topology.relShortCalls'),
		hosted_on: t('message.bubu.topology.relShortHostedOn'),
		contains: t('message.bubu.topology.relShortContains'),
	};
	return map[relType] || fallback || relType;
}

async function fetchGraphs() {
	const wsId = workspaceStore.activeWorkspaceId;
	if (!wsId) return;
	graphsLoading.value = true;
	try {
		const [gRes, tRes] = await Promise.all([
			topologyApi.listGraphs({ page_size: 200 }),
			workspaceApi.listTeams(wsId, { page_size: 100 }).catch(() => ({ results: [] })),
		]);
		graphs.value = gRes.results || [];
		teams.value = tRes.results || [];
		if (activeGraphId.value !== null && !graphs.value.some((g) => g.id === activeGraphId.value)) {
			activeGraphId.value = null;
		}
	} finally {
		graphsLoading.value = false;
	}
}

async function fetchCanvas(resetPage = false) {
	if (resetPage) page.value = 1;
	loading.value = true;
	try {
		const params: Record<string, any> = { page: page.value, page_size: pageSize.value };
		if (activeGraphId.value !== null) params.graph = activeGraphId.value;
		if (searchText.value.trim()) params.search = searchText.value.trim();
		const [listRes, graphRes] = await Promise.all([topologyApi.list(params), topologyApi.graph(activeGraphId.value)]);
		edges.value = listRes.results || [];
		total.value = listRes.count || 0;
		graphNodes.value = graphRes.nodes || [];
		graphEdges.value = graphRes.edges || [];
	} finally {
		loading.value = false;
	}
}

async function selectBusinessGraph(gid: number | null) {
	activeGraphId.value = gid;
	selectedNodeId.value = null;
	searchText.value = '';
	await fetchCanvas(true);
}

function toggleNodeSelect(nodeId: string) {
	if (selectedNodeId.value === nodeId) {
		selectedNodeId.value = null;
		searchText.value = '';
	} else {
		selectedNodeId.value = nodeId;
		searchText.value = nodeId.includes(':') ? nodeId.split(':').slice(1).join(':') : nodeId;
	}
	fetchCanvas(true);
}

function jumpToIncident(incidentId: number) {
	router.push({ path: '/bubusentry/incidents', query: { incident_id: String(incidentId) } });
}

function jumpToNodeAlerts(node: TopologyGraphNode) {
	if (node.key === 'host' || node.key === 'instance') {
		router.push({ path: '/bubusentry/alerts', query: { host: node.value, status: 'firing' } });
		return;
	}
	router.push({ path: '/bubusentry/alerts', query: { label: `${node.key}:${node.value}`, status: 'firing' } });
}

function handleNodeAlertBadgeClick(node: TopologyGraphNode) {
	if (selectedNodeId.value !== node.id) {
		selectedNodeId.value = node.id;
		searchText.value = node.value;
		fetchCanvas(true);
		return;
	}
	const primaryIncident = node.active_incidents?.[0];
	if (primaryIncident) {
		jumpToIncident(primaryIncident.id);
	} else {
		jumpToNodeAlerts(node);
	}
}

async function handleGraphSaved(createdGraphId?: number) {
	if (createdGraphId !== undefined) {
		activeGraphId.value = createdGraphId;
	}
	await fetchGraphs();
	await fetchCanvas(true);
}

async function handleEdgeSaved() {
	await fetchGraphs();
	await fetchCanvas();
}

async function deleteGraph(g: TopologyGraphItem) {
	await ElMessageBox.confirm(
		t('message.bubu.topology.deleteGraphConfirm', { name: g.name, count: g.edge_count }),
		t('message.bubu.topology.deleteGraphTitle'),
		{ type: 'warning' }
	);
	await topologyApi.removeGraph(g.id);
	ElMessage.success(t('message.bubu.topology.graphDeletedMsg'));
	if (activeGraphId.value === g.id) activeGraphId.value = null;
	await fetchGraphs();
	await fetchCanvas(true);
}

async function toggleEdgeActive(row: TopologyEdgeItem) {
	await topologyApi.update(row.id, { is_active: row.is_active });
	ElMessage.success(
		row.is_active ? t('message.bubu.domain.actions.enabled') : t('message.bubu.domain.actions.disabled')
	);
	await fetchGraphs();
	await fetchCanvas();
}

async function deleteEdge(row: TopologyEdgeItem) {
	await ElMessageBox.confirm(
		t('message.bubu.topology.deleteEdgeConfirm', {
			upstream: `${row.upstream_key}:${row.upstream_value}`,
			downstream: `${row.downstream_key}:${row.downstream_value}`,
		}),
		t('message.bubu.topology.deleteEdgeTitle'),
		{ type: 'warning' }
	);
	await topologyApi.remove(row.id);
	ElMessage.success(t('message.bubu.domain.feedback.deleteSuccess'));
	await fetchGraphs();
	await fetchCanvas();
}

async function handleSyncFromCmdb() {
	syncing.value = true;
	try {
		const res = await topologyApi.syncFromCmdb({ graphId: activeGraphId.value });
		ElMessage.success(
			t('message.bubu.topology.cmdbSyncSuccess', {
				graph: res.graph_name || t('message.bubu.topology.defaultGraphName'),
				scanned: res.scanned_assets,
				created: res.created,
				updated: res.updated,
			})
		);
		await fetchGraphs();
		if (res.graph_id && activeGraphId.value === null) {
			activeGraphId.value = res.graph_id;
		}
		await fetchCanvas(true);
	} finally {
		syncing.value = false;
	}
}

async function applyRouteQuery(forceReload = false) {
	const rawGraph = typeof route.query.graph === 'string' ? route.query.graph.trim() : '';
	const rawNode = typeof route.query.node === 'string' ? route.query.node.trim() : '';
	if (!rawGraph && !rawNode) return false;

	let changed = false;
	if (rawGraph === 'all') {
		if (activeGraphId.value !== null) {
			activeGraphId.value = null;
			changed = true;
		}
	} else if (rawGraph && /^\d+$/.test(rawGraph)) {
		const gid = Number(rawGraph);
		if (graphs.value.some((g) => g.id === gid) && activeGraphId.value !== gid) {
			activeGraphId.value = gid;
			changed = true;
		}
	}

	if (rawNode) {
		const nextSearch = rawNode.includes(':') ? rawNode.split(':').slice(1).join(':') : rawNode;
		if (selectedNodeId.value !== rawNode || searchText.value !== nextSearch) {
			selectedNodeId.value = rawNode;
			searchText.value = nextSearch;
			changed = true;
		}
	} else if (rawGraph && selectedNodeId.value !== null) {
		selectedNodeId.value = null;
		searchText.value = '';
		changed = true;
	}

	if (changed || forceReload) {
		await fetchCanvas(true);
	}
	return true;
}

watch(
	() => [route.query.graph, route.query.node],
	async ([g, n]) => {
		if (route.path !== '/bubusentry/topology') return;
		if (!g && !n) return;
		if (!graphs.value.length) await fetchGraphs();
		await applyRouteQuery(true);
	}
);

watch(
	() => workspaceStore.activeWorkspaceId,
	async () => {
		activeGraphId.value = null;
		selectedNodeId.value = null;
		await fetchGraphs();
		await fetchCanvas(true);
	}
);

onMounted(async () => {
	if (!workspaceStore.loaded) await workspaceStore.fetchPermissions();
	await fetchGraphs();
	const handled = await applyRouteQuery(true);
	if (!handled) {
		await fetchCanvas();
	}
});

onActivated(async () => {
	if (route.query.graph || route.query.node) {
		if (!graphs.value.length) await fetchGraphs();
		await applyRouteQuery(true);
	}
});
</script>

<template>
	<div class="bubusentry-page">
		<header class="page-head">
			<div>
				<h2 class="page-title">{{ t('message.bubu.topology.pageTitle') }}</h2>
				<p class="page-desc">
					{{ t('message.bubu.topology.pageDesc') }}
				</p>
			</div>
			<div class="head-actions">
				<el-button v-if="canConfigure" :loading="syncing" @click="handleSyncFromCmdb">
					{{ activeGraph ? t('message.bubu.topology.syncCmdbCurrentBtn') : t('message.bubu.topology.syncCmdbGlobalBtn') }}
				</el-button>
				<el-button v-if="canHandle" type="primary" @click="formDialogsRef?.openCreateEdge()">
					{{ t('message.bubu.topology.newEdgeBtn') }}
				</el-button>
			</div>
		</header>

		<div class="topo-shell">
			<TopologyGraphSidebar
				:graphs="graphs"
				:graphs-loading="graphsLoading"
				:active-graph-id="activeGraphId"
				:can-handle="canHandle"
				@select="selectBusinessGraph"
				@create-graph="formDialogsRef?.openCreateGraph()"
				@edit-graph="(g) => formDialogsRef?.openEditGraph(g)"
				@delete-graph="deleteGraph"
			/>

			<main class="topo-main">
				<div v-if="activeGraph" class="active-biz-banner">
					<div>
						<div style="display: flex; align-items: center; gap: 8px">
							<b style="font-size: 15px; color: var(--ah-ink-strong, #111827)">{{ activeGraph.name }}</b>
							<el-tag v-if="activeGraph.business_domain" size="small" effect="plain">
								{{ activeGraph.business_domain }}
							</el-tag>
							<el-tag v-if="activeGraph.owner_team_name" size="small" type="info" effect="plain">
								{{ t('message.bubu.topology.ownerTeamTag', { name: activeGraph.owner_team_name }) }}
							</el-tag>
							<el-tag v-if="sharedHubCount > 0" size="small" class="shared-hub-tag">
								{{ t('message.bubu.topology.sharedHubTag', { count: sharedHubCount }) }}
							</el-tag>
						</div>
						<div v-if="activeGraph.description" class="biz-desc">{{ activeGraph.description }}</div>
					</div>
					<el-button v-if="canHandle" size="small" @click="formDialogsRef?.openEditGraph(activeGraph)">
						{{ t('message.bubu.topology.editGraphInfoBtn') }}
					</el-button>
				</div>

				<TopologySvgCanvas
					:loading="loading"
					:active-graph="activeGraph"
					:active-graph-id="activeGraphId"
					:graph-nodes="graphNodes"
					:graph-edges="graphEdges"
					:selected-node-id="selectedNodeId"
					@toggle-node="toggleNodeSelect"
					@select-graph="selectBusinessGraph"
					@jump-incident="jumpToIncident"
					@jump-node-alerts="jumpToNodeAlerts"
					@node-alert-badge-click="handleNodeAlertBadgeClick"
				/>

				<div class="table-toolbar">
					<TableSearchInput
						v-model="searchText"
						:placeholder="t('message.bubu.topology.searchPlaceholder')"
						width="260px"
						@search="
							(val: string) => {
								if (!val) selectedNodeId = null;
								fetchCanvas(true);
							}
						"
					/>
					<el-button @click="fetchCanvas(true)">{{ t('message.bubu.domain.actions.search') }}</el-button>
				</div>

				<el-table
					:data="edges"
					v-loading="loading"
					border
					class="surface-table"
					:row-class-name="() => (canHandle ? 'dblclick-row' : '')"
					@row-dblclick="(row: TopologyEdgeItem) => canHandle && formDialogsRef?.openEditEdge(row)"
				>
					<el-table-column v-if="activeGraphId === null" :label="t('message.bubu.topology.colGraph')" width="160">
						<template #default="{ row }">
							<el-tag v-if="row.graph_name" size="small" effect="light">{{ row.graph_name }}</el-tag>
							<span v-else class="biz-meta">{{ t('message.bubu.topology.unclassified') }}</span>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.topology.colUpstream')" min-width="190">
						<template #default="{ row }">
							<el-tag size="small" effect="plain" class="mono">{{ row.upstream_key }}</el-tag>
							<b style="margin-left: 6px">{{ row.upstream_value }}</b>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.topology.colRelation')" width="160">
						<template #default="{ row }">
							<el-tag size="small" type="primary" effect="light">
								{{ relationShortLabel(row.relation_type, row.relation_label) }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.topology.colDownstream')" min-width="190">
						<template #default="{ row }">
							<el-tag size="small" effect="plain" class="mono">{{ row.downstream_key }}</el-tag>
							<b style="margin-left: 6px">{{ row.downstream_value }}</b>
						</template>
					</el-table-column>
					<el-table-column :label="t('message.bubu.topology.colSource')" width="92" align="center">
						<template #default="{ row }">
							<el-tag size="small" :type="row.source === 'cmdb' ? 'success' : 'info'" effect="plain">
								{{ row.source === 'cmdb' ? t('message.bubu.topology.sourceCmdb') : t('message.bubu.topology.sourceManual') }}
							</el-tag>
						</template>
					</el-table-column>
					<el-table-column prop="description" :label="t('message.bubu.topology.colDescription')" min-width="150" show-overflow-tooltip />
					<el-table-column :label="t('message.bubu.topology.colEnabled')" width="72" align="center">
						<template #default="{ row }">
							<el-switch v-model="row.is_active" :disabled="!canHandle" @click.stop @change="toggleEdgeActive(row)" />
						</template>
					</el-table-column>
					<el-table-column v-if="canHandle" :label="t('message.bubu.topology.colActions')" width="120" fixed="right">
						<template #default="{ row }">
							<el-button link type="primary" @click.stop="formDialogsRef?.openEditEdge(row)">
								{{ t('message.bubu.domain.actions.edit') }}
							</el-button>
							<el-button link type="danger" @click.stop="deleteEdge(row)">
								{{ t('message.bubu.domain.actions.delete') }}
							</el-button>
						</template>
					</el-table-column>
				</el-table>

				<PaginationBar v-model:page="page" v-model:page-size="pageSize" :total="total" @change="fetchCanvas()" />
			</main>
		</div>

		<TopologyFormDialogs
			ref="formDialogsRef"
			:graphs="graphs"
			:teams="teams"
			:active-graph-id="activeGraphId"
			:can-handle="canHandle"
			@graph-saved="handleGraphSaved"
			@edge-saved="handleEdgeSaved"
		/>
	</div>
</template>

<style scoped lang="scss">
.bubusentry-page {
	padding: 20px;
	background: var(--ah-bg, #f6f7f9);
	min-height: calc(100vh - 84px);
}
.page-head {
	display: flex;
	justify-content: space-between;
	align-items: flex-start;
	margin-bottom: 14px;
	gap: 16px;
}
.head-actions {
	display: flex;
	gap: 8px;
	flex-shrink: 0;
}
.page-title {
	margin: 0;
	font-size: 20px;
	font-weight: 600;
	color: var(--ah-ink-strong, #111827);
}
.page-desc {
	margin: 4px 0 0;
	font-size: 13px;
	color: var(--ah-ink-muted, #6b7280);
}
.topo-shell {
	display: grid;
	grid-template-columns: 270px 1fr;
	gap: 14px;
	align-items: start;
}
.topo-main {
	min-width: 0;
}
.active-biz-banner {
	background: var(--ah-surface, #ffffff);
	border: 1px solid var(--ah-border, #e5e7eb);
	border-radius: 6px;
	padding: 10px 14px;
	margin-bottom: 12px;
	display: flex;
	justify-content: space-between;
	align-items: center;
	gap: 12px;
}
.biz-desc {
	margin-top: 4px;
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.biz-meta {
	font-size: 12px;
	color: var(--ah-ink-muted, #6b7280);
}
.shared-hub-tag {
	background: var(--ah-tint-purple-bg, #faf5ff);
	color: var(--ah-tint-purple-fg, #7e22ce);
	border-color: var(--ah-tint-purple-border, #d8b4fe);
}
.table-toolbar {
	display: flex;
	gap: 8px;
	margin-bottom: 10px;
}
.surface-table {
	background: var(--ah-surface, #ffffff);
	border-radius: 6px;
}
.mono {
	font-family: 'JetBrains Mono', 'SFMono-Regular', Menlo, monospace;
	font-size: 12px;
}
@container bubu-main (max-width: 1360px) {
	.topo-shell {
		grid-template-columns: 230px minmax(0, 1fr);
		gap: 12px;
	}
}
@container bubu-main (max-width: 960px) {
	.topo-shell {
		grid-template-columns: 1fr;
	}
}
@media (max-width: 980px) {
	.topo-shell {
		grid-template-columns: 1fr;
	}
}
</style>
